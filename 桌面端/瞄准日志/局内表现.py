"""KovaaK's 每局 Performance.perf 的局内表现时间线。

这个模块只读取游戏自己写出的补充事件文件。它不是官方结算来源，也不替代
Stats CSV 或用户确认过的指标：只有分数和击杀都能与已确认结算对账时，时间线
才会被界面和 AI 复盘使用。

事件文件的 protobuf 风格 wire 结构来自对真实游戏的观察；未公开、可能随游戏
更新变化。解析器只依赖 Python 标准库，遇到未知字段会跳过，遇到损坏或口径不符
会降级为不可用，绝不影响对局导入。
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import struct
import zlib
from pathlib import Path
from typing import Any, Iterator

from . import 时间工具 as timeutil


MAX_PERF_BYTES = 8 * 1024 * 1024
MAX_EVENTS = 50_000
MAX_EVENT_MS = 24 * 60 * 60 * 1000
MAX_POINTS = 240
MAX_AI_BUCKETS = 20

STATUS_AVAILABLE = "available"
STATUS_MISSING = "missing"
STATUS_ERROR = "error"
STATUS_UNVERIFIED = "unverified"
STATUS_UNSUPPORTED = "unsupported"

EVENT_COUNT_FIELDS = {
    2: "shotsFired",
    3: "shotsHit",
    4: "shotsMissed",
    8: "kills",
    9: "deaths",
    10: "overshoots",
    12: "reloads",
    13: "pauseCount",
}
EVENT_FLOAT_FIELDS = {
    5: "damageDone",
    6: "damagePossible",
    7: "score",
    11: "playerDamageTaken",
    14: "distanceTraveled",
    15: "mbsPoints",
}
EVENT_VALUE_FIELDS = {
    16: "targetSize",
    17: "targetSpeed",
    18: "randomSensScale",
}
EVENT_NAMES = {**EVENT_COUNT_FIELDS, **EVENT_FLOAT_FIELDS, **EVENT_VALUE_FIELDS}

TIMELINE_NOTES = [
    "来自 KovaaK's 写出的 Performance.perf 增量事件，不是逐帧画面分析；时间精度和计数口径由游戏文件决定。",
    "分数、击杀已与同局结算对账；射数、命中只有在与结算汇总一致时才展示并作为复盘依据。",
    "时间线只是局内节奏的补充证据；结算汇总仍以数据库里已确认的指标为准。",
]
SHOTS_UNMATCHED_NOTE = "本局射数/命中事件与结算口径不一致，已隐藏命中率曲线，也不作为复盘依据。"


class PerformanceError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    value = 0
    shift = 0
    for _ in range(10):
        if pos >= len(data):
            raise PerformanceError("truncated", "表现事件文件在数字字段中途结束")
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
    raise PerformanceError("bad_varint", "表现事件文件含有无法解析的数字字段")


def _iter_fields(data: bytes) -> Iterator[tuple[int, int, Any]]:
    """Yield (field_number, wire_type, value) for protobuf-style wire data."""
    pos = 0
    size = len(data)
    while pos < size:
        tag, pos = _read_varint(data, pos)
        field_no = tag >> 3
        wire_type = tag & 7
        if field_no <= 0:
            raise PerformanceError("bad_tag", "表现事件文件含有无效字段编号")
        if wire_type == 0:
            value, pos = _read_varint(data, pos)
        elif wire_type == 1:
            if pos + 8 > size:
                raise PerformanceError("truncated", "表现事件文件的 64 位字段不完整")
            value = data[pos:pos + 8]
            pos += 8
        elif wire_type == 2:
            length, pos = _read_varint(data, pos)
            if length > size - pos:
                raise PerformanceError("truncated", "表现事件文件的分段长度超出文件范围")
            value = data[pos:pos + length]
            pos += length
        elif wire_type == 5:
            if pos + 4 > size:
                raise PerformanceError("truncated", "表现事件文件的 32 位字段不完整")
            value = data[pos:pos + 4]
            pos += 4
        else:
            # Groups are obsolete and never produced by the observed files.
            raise PerformanceError("unsupported_wire", f"表现事件文件使用了不支持的编码类型 {wire_type}")
        yield field_no, wire_type, value


def _as_int32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value >= 0x80000000 else value


def _parse_count_message(data: bytes) -> int:
    for field_no, wire_type, value in _iter_fields(data):
        if field_no == 1:
            if wire_type != 0:
                raise PerformanceError("bad_count", "表现事件文件的计数字段类型不正确")
            return _as_int32(int(value))
    raise PerformanceError("missing_count", "表现事件文件的计数事件没有数值")


def _parse_float_message(data: bytes) -> float:
    for field_no, wire_type, value in _iter_fields(data):
        if field_no == 1:
            if wire_type != 5:
                raise PerformanceError("bad_float", "表现事件文件的小数字段类型不正确")
            number = float(struct.unpack("<f", value)[0])
            if not math.isfinite(number):
                raise PerformanceError("nan", "表现事件文件含有非有限数值")
            return number
    raise PerformanceError("missing_float", "表现事件文件的小数事件没有数值")


def _parse_header(data: bytes) -> dict[str, Any]:
    header: dict[str, Any] = {
        "scenario_name": "",
        "scenario_hash": "",
        "challenge_start_utc": None,
        "schema_version": None,
    }
    for field_no, wire_type, value in _iter_fields(data):
        if field_no in (1, 2):
            if wire_type != 2:
                raise PerformanceError("bad_header", "表现事件文件头部的文本字段类型不正确")
            try:
                text = value.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise PerformanceError("bad_header", "表现事件文件头部的文本不是 UTF-8") from exc
            if field_no == 1:
                header["scenario_name"] = text.strip()
            else:
                header["scenario_hash"] = text.strip()
        elif field_no in (3, 4):
            if wire_type != 0:
                raise PerformanceError("bad_header", "表现事件文件头部的数字字段类型不正确")
            header["challenge_start_utc" if field_no == 3 else "schema_version"] = int(value)
    if not header["scenario_name"]:
        raise PerformanceError("missing_header", "表现事件文件没有场景名，无法确认属于这一局")
    return header


def _parse_event(data: bytes) -> dict[str, Any] | None:
    timestamp: float | None = None
    payload_type: str | None = None
    payload_value: int | float | None = None
    for field_no, wire_type, value in _iter_fields(data):
        if field_no == 1:
            if wire_type != 5:
                raise PerformanceError("bad_time", "表现事件的时间字段类型不正确")
            timestamp = float(struct.unpack("<f", value)[0])
        elif field_no in EVENT_COUNT_FIELDS:
            payload_type = EVENT_COUNT_FIELDS[field_no]
            payload_value = _parse_count_message(value)
        elif field_no in EVENT_FLOAT_FIELDS:
            payload_type = EVENT_FLOAT_FIELDS[field_no]
            payload_value = _parse_float_message(value)
        elif field_no in EVENT_VALUE_FIELDS:
            payload_type = EVENT_VALUE_FIELDS[field_no]
            payload_value = _parse_float_message(value)
        # Unknown fields are skipped by _iter_fields and deliberately ignored.
    if payload_type is None:
        return None
    if timestamp is None:
        raise PerformanceError("missing_time", "表现事件缺少时间戳")
    if not math.isfinite(timestamp) or timestamp < 0 or timestamp * 1000 > MAX_EVENT_MS:
        raise PerformanceError("bad_time", "表现事件的时间超出有效范围")
    return {
        "t_ms": int(round(timestamp * 1000.0)),
        "type": payload_type,
        "value": payload_value,
    }


def parse_performance_bytes(data: bytes) -> dict[str, Any]:
    if not data:
        raise PerformanceError("empty", "表现事件文件是空的")
    if len(data) > MAX_PERF_BYTES:
        raise PerformanceError("too_large", "表现事件文件超过 8 MB，为避免拖慢软件未读取")
    header: dict[str, Any] | None = None
    events: list[dict[str, Any]] = []
    for field_no, wire_type, value in _iter_fields(data):
        if field_no == 1:
            if wire_type != 2:
                raise PerformanceError("bad_header", "表现事件文件头部类型不正确")
            header = _parse_header(value)
        elif field_no == 2:
            if wire_type != 2:
                raise PerformanceError("bad_event", "表现事件记录类型不正确")
            event = _parse_event(value)
            if event is not None:
                events.append(event)
                if len(events) > MAX_EVENTS:
                    raise PerformanceError("too_many_events", "表现事件数量超过 5 万条，未读取")
    if header is None:
        raise PerformanceError("missing_header", "表现事件文件没有文件头")
    if not events:
        raise PerformanceError("no_events", "表现事件文件没有可识别的事件")
    events.sort(key=lambda item: item["t_ms"])
    return {"header": header, "events": events}


def parse_performance_file(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    size = source.stat().st_size
    if size > MAX_PERF_BYTES:
        raise PerformanceError("too_large", "表现事件文件超过 8 MB，为避免拖慢软件未读取")
    return parse_performance_bytes(source.read_bytes())


def matching_perf_path(stats_path: str | Path) -> Path:
    """Return the game's sibling performances file for a Stats CSV path."""
    stats = Path(stats_path)
    suffix = " Stats.csv"
    if stats.name.lower().endswith(suffix.lower()):
        stem = stats.name[:-len(suffix)]
    else:
        stem = stats.stem
    return stats.parent.parent / "performances" / f"{stem} Performance.perf"


def _totals(events: list[dict[str, Any]]) -> dict[str, float]:
    totals: dict[str, float] = {}
    for event in events:
        name = event["type"]
        value = event["value"]
        if isinstance(value, (int, float)) and math.isfinite(float(value)):
            totals[name] = totals.get(name, 0.0) + float(value)
    return totals


def _close(actual: float | None, target: float | None, tolerance: float) -> bool:
    if actual is None or target is None:
        return False
    return abs(float(actual) - float(target)) <= tolerance


def _finite_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def validate_performance(
    parsed: dict[str, Any],
    *,
    official_score: float | None,
    official_kills: float | None,
    official_shots: float | None,
    official_hits: float | None,
    duration_ms: int | None,
) -> dict[str, Any]:
    """Compare event totals with the official round summary.

    Only score and kills gate the timeline. Shot/hit counters are optional and
    are exposed only when both match, because some scenarios count them on a
    different basis from the Stats CSV.
    """
    events = parsed["events"]
    totals = _totals(events)
    # A 0-kill run legitimately has no `kills` event at all; treat a missing
    # counter as zero so it can be reconciled with an official zero.
    score_event = totals.get("score", 0.0)
    kills_event = totals.get("kills", 0.0)
    score_target = _finite_number(official_score)
    kills_target = _finite_number(official_kills)
    shots_target = _finite_number(official_shots)
    hits_target = _finite_number(official_hits)
    score_ok = score_target is not None and _close(
        score_event, score_target, max(0.05, abs(score_target) * 0.001)
    )
    kills_ok = kills_target is not None and _close(kills_event, kills_target, 0.01)
    issues: list[str] = []
    if score_target is None:
        issues.append("本局官方分数尚未确认，无法核对表现事件")
    elif not score_ok:
        issues.append(f"事件分数合计 {score_event!r} 与结算分数 {score_target:g} 不一致")
    if kills_target is None:
        issues.append("本局没有已确认的击杀数，无法核对表现事件")
    elif not kills_ok:
        issues.append(f"事件击杀合计 {kills_event!r} 与结算击杀 {kills_target:g} 不一致")
    last_ms = max((int(event["t_ms"]) for event in events), default=0)
    # AimLog 的 duration_ms 对部分 KovaaK's 场景不是权威值：有 (60 sec) 后缀时
    # 来自文件名，否则来自第一杀到结束的时间，常短于游戏实际计时（实测有的 60
    # 秒场景只记到 38–55 秒，也有多分钟挑战）。因此这里不以它截断事件；解析层
    # 已限制非负、有限且不超过 24 小时。配对与口径由同名文件和 score/kills 对账负责。
    time_ok = True
    shots_reconciled = (
        _close(totals.get("shotsFired"), shots_target, 0.01)
        and _close(totals.get("shotsHit"), hits_target, 0.01)
    )
    available = bool(score_ok and kills_ok and time_ok and events)
    reason = "；".join(issues)
    validation = {
        "score": {"matches": bool(score_ok), "event_total": _round_num(score_event), "official_total": _round_num(score_target)},
        "kills": {"matches": bool(kills_ok), "event_total": _round_num(kills_event), "official_total": _round_num(kills_target)},
        "shot_counts": {
            "reconciled": bool(shots_reconciled),
            "event_total": {
                "shots": _round_num(totals.get("shotsFired")),
                "hits": _round_num(totals.get("shotsHit")),
            },
            "official_total": {"shots": _round_num(shots_target), "hits": _round_num(hits_target)},
        },
        "time_ok": bool(time_ok),
    }
    return {
        "status": STATUS_AVAILABLE if available else STATUS_UNVERIFIED,
        "available": available,
        "reason": reason,
        "totals": {name: _round_num(value) for name, value in sorted(totals.items())},
        "validation": validation,
        "shots_reconciled": bool(shots_reconciled),
        "last_event_ms": last_ms,
    }


def _round_num(value: Any, digits: int = 6) -> float | None:
    number = _finite_number(value)
    return round(number, digits) if number is not None else None


def _nice_bucket_ms(end_ms: int, max_buckets: int) -> tuple[int, int]:
    if end_ms <= 0:
        return 1000, 1
    desired = end_ms / max_buckets
    candidates = [1000, 2000, 5000, 10000, 15000, 30000, 60000, 90000, 120000, 180000, 300000, 600000]
    for candidate in candidates:
        if candidate >= desired:
            step = candidate
            break
    else:
        step = int(math.ceil(desired / 600000.0)) * 600000
    return int(step), int(math.ceil(end_ms / step))


def build_buckets(
    events: list[dict[str, Any]],
    duration_ms: int | None,
    *,
    include_shots: bool,
    max_buckets: int = MAX_AI_BUCKETS,
) -> list[dict[str, Any]]:
    last_ms = max((int(event["t_ms"]) for event in events), default=0)
    end_ms = max(int(duration_ms or 0), last_ms, 1)
    step, count = _nice_bucket_ms(end_ms, max_buckets)
    rows: list[dict[str, Any]] = []
    for index in range(count):
        row: dict[str, Any] = {
            "start_ms": index * step,
            "end_ms": min((index + 1) * step, end_ms),
            "score_delta": 0.0,
            "kills_delta": 0,
        }
        if include_shots:
            row.update({"shots_delta": 0, "hits_delta": 0})
        rows.append(row)
    for event in events:
        index = min(count - 1, max(0, int(int(event["t_ms"]) // step)))
        target = rows[index]
        name = event["type"]
        value = event["value"]
        if name == "score":
            target["score_delta"] += float(value)
        elif name == "kills":
            target["kills_delta"] += int(value)
        elif include_shots and name == "shotsFired":
            target["shots_delta"] += int(value)
        elif include_shots and name == "shotsHit":
            target["hits_delta"] += int(value)
    for row in rows:
        row["score_delta"] = _round_num(row["score_delta"], 4) or 0.0
        if include_shots:
            shots = int(row["shots_delta"])
            hits = int(row["hits_delta"])
            row["accuracy_pct"] = round(100.0 * hits / shots, 2) if shots > 0 else None
    return rows


def build_series(
    events: list[dict[str, Any]],
    duration_ms: int | None,
    *,
    include_shots: bool,
    max_points: int = MAX_POINTS,
) -> list[dict[str, Any]]:
    last_ms = max((int(event["t_ms"]) for event in events), default=0)
    end_ms = max(int(duration_ms or 0), last_ms, 1)
    step = max(1, int(math.ceil(end_ms / max(1, max_points - 1))))
    points_t = list(range(0, end_ms + 1, step))
    if points_t[-1] != end_ms:
        points_t.append(end_ms)
    ordered = sorted(events, key=lambda event: int(event["t_ms"]))
    totals = {"score": 0.0, "kills": 0, "shots": 0, "hits": 0}
    index = 0
    series: list[dict[str, Any]] = []
    for now in points_t:
        while index < len(ordered) and int(ordered[index]["t_ms"]) <= now:
            event = ordered[index]
            event_type = event["type"]
            if event_type == "score":
                totals["score"] += float(event["value"])
            elif event_type == "kills":
                totals["kills"] += int(event["value"])
            elif include_shots and event_type == "shotsFired":
                totals["shots"] += int(event["value"])
            elif include_shots and event_type == "shotsHit":
                totals["hits"] += int(event["value"])
            index += 1
        point: dict[str, Any] = {
            "t_ms": int(now),
            "score": _round_num(totals["score"], 4) or 0.0,
            "kills": int(totals["kills"]),
        }
        if include_shots:
            point["shots"] = int(totals["shots"])
            point["hits"] = int(totals["hits"])
        series.append(point)
    return series


def _events_blob(events: list[dict[str, Any]]) -> bytes:
    payload = [[int(event["t_ms"]), event["type"], event["value"]] for event in events]
    return zlib.compress(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 6)


def _events_from_blob(blob: bytes | None) -> list[dict[str, Any]]:
    if not blob:
        return []
    raw = json.loads(zlib.decompress(bytes(blob)).decode("utf-8"))
    if not isinstance(raw, list):
        raise ValueError("invalid events blob")
    events: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, list) or len(item) != 3:
            raise ValueError("invalid event row")
        events.append({"t_ms": int(item[0]), "type": str(item[1]), "value": item[2]})
    return events


def _load_round(conn: sqlite3.Connection, round_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT r.id, r.game, r.source, r.source_ref, r.score, r.score_state,
               r.duration_ms, r.project_id, p.name AS project_name
        FROM rounds r JOIN projects p ON p.id = r.project_id
        WHERE r.id = ?
        """,
        (int(round_id),),
    ).fetchone()
    if row is None:
        return None
    data = dict(row)
    metrics = {
        m["key"]: {"value": m["value"], "state": m["state"]}
        for m in conn.execute(
            "SELECT key, value, state FROM metrics WHERE round_id = ? AND key IN ('score','kills','shots','hits')",
            (int(round_id),),
        ).fetchall()
    }
    data["metrics"] = metrics
    return data


def _confirmed_metric(metrics: dict[str, Any], key: str) -> float | None:
    item = metrics.get(key) or {}
    if item.get("state") != "confirmed":
        return None
    return _finite_number(item.get("value"))


def _official_targets(round_row: dict[str, Any]) -> dict[str, float | None]:
    metrics = round_row.get("metrics") or {}
    official_score = _finite_number(round_row.get("score")) if round_row.get("score_state") == "confirmed" else None
    if official_score is None:
        official_score = _confirmed_metric(metrics, "score")
    kills_target = _confirmed_metric(metrics, "kills")
    shots_target = _confirmed_metric(metrics, "shots")
    hits_target = _confirmed_metric(metrics, "hits")
    if kills_target is None or shots_target is None or hits_target is None:
        fallback = _csv_targets(str(round_row.get("source_ref") or ""))
        if kills_target is None:
            kills_target = fallback.get("kills")
        if shots_target is None:
            shots_target = fallback.get("shots")
        if hits_target is None:
            hits_target = fallback.get("hits")
    return {"score": official_score, "kills": kills_target, "shots": shots_target, "hits": hits_target}


def _csv_targets(stats_ref: str) -> dict[str, float | None]:
    """Fallback for old rows that lack a confirmed metric row."""
    if not stats_ref:
        return {"kills": None, "shots": None, "hits": None}
    try:
        from . import 导入 as importer

        parsed = importer.parse_kovaaks_shot_rows(stats_ref)
        rows = parsed.get("rows") or []
        return {
            "kills": float(len(rows)),
            "shots": sum(float(row.get("shots") or 0) for row in rows),
            "hits": sum(float(row.get("hits") or 0) for row in rows),
        }
    except Exception:
        return {"kills": None, "shots": None, "hits": None}


def _store(
    conn: sqlite3.Connection,
    round_id: int,
    *,
    status: str,
    error: str = "",
    perf_version: int | None = None,
    scenario_name: str = "",
    scenario_hash: str = "",
    challenge_start_utc: int | None = None,
    events: list[dict[str, Any]] | None = None,
    totals: dict[str, Any] | None = None,
    validation: dict[str, Any] | None = None,
    source_sha256: str = "",
) -> None:
    now = timeutil.utc_now_iso()
    events = events or []
    conn.execute(
        """
        INSERT INTO round_performance(
          round_id, status, perf_version, scenario_name, scenario_hash,
          challenge_start_utc, event_count, totals_json, validation_json,
          events_z, source_sha256, error, checked_at, updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(round_id) DO UPDATE SET
          status=excluded.status, perf_version=excluded.perf_version,
          scenario_name=excluded.scenario_name, scenario_hash=excluded.scenario_hash,
          challenge_start_utc=excluded.challenge_start_utc,
          event_count=excluded.event_count, totals_json=excluded.totals_json,
          validation_json=excluded.validation_json, events_z=excluded.events_z,
          source_sha256=excluded.source_sha256, error=excluded.error,
          checked_at=excluded.checked_at, updated_at=excluded.updated_at
        """,
        (
            int(round_id),
            status,
            perf_version,
            scenario_name[:500],
            scenario_hash[:200],
            challenge_start_utc,
            len(events),
            json.dumps(totals or {}, ensure_ascii=False, sort_keys=True),
            json.dumps(validation or {}, ensure_ascii=False, sort_keys=True),
            _events_blob(events) if events else None,
            source_sha256,
            error[:600],
            now,
            now,
        ),
    )


def _status_result(round_id: int, status: str, error: str = "") -> dict[str, Any]:
    return {"round_id": int(round_id), "status": status, "available": status == STATUS_AVAILABLE, "error": error}


def sync_round_performance(conn: sqlite3.Connection, round_id: int, *, force: bool = False) -> dict[str, Any]:
    """Read and snapshot one round's performance file. Caller commits."""
    round_row = _load_round(conn, round_id)
    if round_row is None:
        return _status_result(round_id, STATUS_ERROR, "对局不存在")
    if round_row.get("game") != "kovaaks":
        return _status_result(round_id, STATUS_UNSUPPORTED)
    existing = conn.execute("SELECT * FROM round_performance WHERE round_id = ?", (int(round_id),)).fetchone()
    if existing is not None and not force and existing["status"] == STATUS_AVAILABLE:
        return _status_result(round_id, STATUS_AVAILABLE)
    stats_ref = str(round_row.get("source_ref") or "")
    if not stats_ref:
        _store(conn, round_id, status=STATUS_MISSING, error="这一局没有保存 Stats CSV 的来源信息，无法查找局内表现文件")
        return _status_result(round_id, STATUS_MISSING, "这一局没有保存 Stats CSV 的来源信息")
    perf_path = matching_perf_path(stats_ref)
    if not perf_path.is_file():
        error = "没有找到同名的 Performance.perf；游戏可能尚未写出，或该文件已被清除"
        _store(conn, round_id, status=STATUS_MISSING, error=error)
        return _status_result(round_id, STATUS_MISSING, error)
    try:
        data = perf_path.read_bytes()
        sha256 = hashlib.sha256(data).hexdigest()
        parsed = parse_performance_bytes(data)
    except PerformanceError as exc:
        _store(conn, round_id, status=STATUS_ERROR, error=exc.message)
        return _status_result(round_id, STATUS_ERROR, exc.message)
    except OSError as exc:
        error = f"无法读取局内表现文件：{exc}"
        _store(conn, round_id, status=STATUS_ERROR, error=error)
        return _status_result(round_id, STATUS_ERROR, error)
    targets = _official_targets(round_row)
    checked = validate_performance(
        parsed,
        official_score=targets["score"],
        official_kills=targets["kills"],
        official_shots=targets["shots"],
        official_hits=targets["hits"],
        duration_ms=round_row.get("duration_ms"),
    )
    header = parsed["header"]
    _store(
        conn,
        round_id,
        status=checked["status"],
        error=checked["reason"],
        perf_version=header.get("schema_version"),
        scenario_name=header.get("scenario_name") or "",
        scenario_hash=header.get("scenario_hash") or "",
        challenge_start_utc=header.get("challenge_start_utc"),
        events=parsed["events"],
        totals=checked["totals"],
        validation=checked["validation"],
        source_sha256=sha256,
    )
    return _status_result(round_id, checked["status"], checked["reason"])


def sync_due_performances(conn: sqlite3.Connection, *, force: bool = False, limit: int = 500) -> dict[str, int]:
    """Backfill new/previous rounds and retry missing files on normal scans.

    `error` and `unverified` results are retried only by a forced scan; this
    avoids repeatedly parsing a broken or口径不一致 file every five seconds.
    """
    rows = conn.execute(
        """
        SELECT r.id, COALESCE(rp.status, '') AS perf_status
        FROM rounds r LEFT JOIN round_performance rp ON rp.round_id = r.id
        WHERE r.game = 'kovaaks' AND r.source_ref <> ''
        ORDER BY r.id
        """
    ).fetchall()
    counts = {"checked": 0, STATUS_AVAILABLE: 0, STATUS_MISSING: 0, STATUS_ERROR: 0, STATUS_UNVERIFIED: 0}
    for row in rows:
        if counts["checked"] >= limit:
            break
        status = row["perf_status"] or ""
        if not force and status not in ("", STATUS_MISSING):
            continue
        counts["checked"] += 1
        try:
            result = sync_round_performance(conn, int(row["id"]), force=force)
            counts[result["status"]] = counts.get(result["status"], 0) + 1
        except Exception:
            counts[STATUS_ERROR] += 1
    conn.commit()
    return counts


def _round_performance_row(conn: sqlite3.Connection, round_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT rp.*, r.duration_ms, r.game
        FROM rounds r LEFT JOIN round_performance rp ON rp.round_id = r.id
        WHERE r.id = ?
        """,
        (int(round_id),),
    ).fetchone()


def _unavailable(round_id: int, status: str, reason: str) -> dict[str, Any]:
    return {
        "round_id": int(round_id),
        "available": False,
        "status": status,
        "reason": reason or "这一局没有可用的局内表现时间线",
    }


def get_round_performance(conn: sqlite3.Connection, round_id: int, *, for_ai: bool = False) -> dict[str, Any] | None:
    """Return safe display/AI data only after local validation. None = no such round."""
    row = _round_performance_row(conn, round_id)
    if row is None:
        return None
    if row["game"] != "kovaaks":
        return _unavailable(round_id, STATUS_UNSUPPORTED, "目前只有 KovaaK's 写出的局内表现文件；Aimlabs 暂无对应时间线")
    if row["status"] is None:
        return _unavailable(round_id, STATUS_MISSING, "这一局还没有局内表现数据；下一次扫描会自动尝试读取")
    status = str(row["status"])
    reason = str(row["error"] or "")
    if status != STATUS_AVAILABLE:
        return _unavailable(round_id, status, reason)
    try:
        events = _events_from_blob(row["events_z"])
        validation = json.loads(row["validation_json"] or "{}")
        if not events:
            raise ValueError("empty events")
    except Exception:
        return _unavailable(round_id, STATUS_ERROR, "已保存的局内表现快照无法读取；可在记录页重新扫描后重试")
    # 结算或手动指标可能在快照生成后被修改；不能继续把旧快照的“已对账”
    # 标记当成当前事实。这里用当前官方值重新核对事件合计，不一致就不展示/AI 不用。
    current_round = _load_round(conn, round_id)
    if current_round is None:
        return _unavailable(round_id, STATUS_MISSING, "对局已不存在")
    current = _official_targets(current_round)
    score_events = _finite_number((((validation.get("score") or {}).get("event_total"))))
    kills_events = _finite_number((((validation.get("kills") or {}).get("event_total"))))
    score_now = current.get("score")
    kills_now = current.get("kills")
    score_ok = score_now is not None and _close(score_events, score_now, max(0.05, abs(score_now) * 0.001))
    kills_ok = kills_now is not None and _close(kills_events, kills_now, 0.01)
    if not (score_ok and kills_ok):
        return _unavailable(round_id, STATUS_UNVERIFIED, "本局的结算分数或击杀在生成时间线后被修改，与表现事件不再一致；请重新扫描以重新对账")
    shot_counts = validation.get("shot_counts") or {}
    shot_event = shot_counts.get("event_total") or {}
    include_shots = (
        _close(_finite_number(shot_event.get("shots")), current.get("shots"), 0.01)
        and _close(_finite_number(shot_event.get("hits")), current.get("hits"), 0.01)
    )
    validation = json.loads(json.dumps(validation, ensure_ascii=False))
    validation.setdefault("score", {})["official_total"] = _round_num(score_now)
    validation["score"]["matches"] = True
    validation.setdefault("kills", {})["official_total"] = _round_num(kills_now)
    validation["kills"]["matches"] = True
    validation.setdefault("shot_counts", {})["reconciled"] = bool(include_shots)
    validation["shot_counts"]["official_total"] = {
        "shots": _round_num(current.get("shots")),
        "hits": _round_num(current.get("hits")),
    }
    duration = row["duration_ms"]
    buckets = build_buckets(events, duration, include_shots=include_shots)
    notes = list(TIMELINE_NOTES)
    if not include_shots:
        notes.append(SHOTS_UNMATCHED_NOTE)
    for_common: dict[str, Any] = {
        "round_id": int(round_id),
        "available": True,
        "status": STATUS_AVAILABLE,
        "perf_version": row["perf_version"],
        "event_count": int(row["event_count"] or len(events)),
        "duration_ms": max(int(duration or 0), max((event["t_ms"] for event in events), default=0)),
        "shot_counts_reconciled": include_shots,
        "validation": validation,
        "buckets": buckets,
        "notes": notes,
    }
    if for_ai:
        return for_common
    return {
        **for_common,
        "series": build_series(events, duration, include_shots=include_shots),
        "updated_at": row["updated_at"],
    }


def evidence_for_round(conn: sqlite3.Connection, round_id: int) -> dict[str, Any]:
    data = get_round_performance(conn, round_id, for_ai=True)
    if data is None:
        return {"available": False, "status": STATUS_MISSING, "reason": "对局不存在"}
    if not data.get("available"):
        return {"available": False, "status": data.get("status"), "reason": data.get("reason")}
    return data
