from __future__ import annotations

import csv
import glob
import hashlib
import math
import os
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import 数据库 as db, 时间工具 as timeutil, 局内表现 as performance

METRIC_DEFS: dict[str, dict[str, Any]] = {
    "score": {"label": "分数", "unit": "分", "direction": "higher", "decimals": 0, "primary": 1},
    "accuracy": {"label": "准确率", "unit": "%", "direction": "higher", "decimals": 2, "primary": 1},
    "kills": {"label": "击杀", "unit": "", "direction": "higher", "decimals": 0, "primary": 1},
    "shots": {"label": "射击", "unit": "", "direction": "neutral", "decimals": 0, "primary": 1},
    "hits": {"label": "命中", "unit": "", "direction": "higher", "decimals": 0, "primary": 1},
    "misses": {"label": "未命中", "unit": "", "direction": "lower", "decimals": 0, "primary": 0},
    "avg_kill_time": {"label": "平均击杀时间", "unit": "秒", "direction": "lower", "decimals": 3, "primary": 1},
    "kills_per_sec": {"label": "每秒击杀", "unit": "", "direction": "higher", "decimals": 3, "primary": 1},
    "targets": {"label": "目标数", "unit": "", "direction": "higher", "decimals": 0, "primary": 1},
    "damage": {"label": "伤害", "unit": "", "direction": "higher", "decimals": 1, "primary": 0},
    "damage_possible": {"label": "潜在伤害", "unit": "", "direction": "higher", "decimals": 1, "primary": 0},
    "efficiency": {"label": "效率", "unit": "%", "direction": "higher", "decimals": 2, "primary": 0},
    "reaction_time": {"label": "反应时间", "unit": "毫秒", "direction": "lower", "decimals": 1, "primary": 1},
    "headshots": {"label": "爆头", "unit": "", "direction": "higher", "decimals": 0, "primary": 0},
    "bodyshots": {"label": "命中身体", "unit": "", "direction": "higher", "decimals": 0, "primary": 0},
    "over_shots": {"label": "多余射击", "unit": "", "direction": "lower", "decimals": 0, "primary": 0},
}

AIMLABS_MAP = {
    "accTotal": "accuracy",
    "killTotal": "kills",
    "shotsTotal": "shots",
    "hitsTotal": "hits",
    "missesTotal": "misses",
    "timePerKill": "avg_kill_time",
    "killsPerSec": "kills_per_sec",
    "targetsTotal": "targets",
    "damageTotal": "damage",
    "rtTotal": "reaction_time",
    "headshots": "headshots",
    "bodyshots": "bodyshots",
}


def _humanize(key: str) -> str:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key).replace("_", " ").strip()
    return s[:1].upper() + s[1:] if s else key


def make_metric(
    key: str,
    value: float | None,
    *,
    source: str,
    state: str = "confirmed",
    label: str | None = None,
    unit: str | None = None,
    direction: str | None = None,
    decimals: int | None = None,
    primary: bool | None = None,
    raw_text: str | None = None,
    confidence: float | None = None,
) -> dict[str, Any]:
    d = METRIC_DEFS.get(key, {})
    return {
        "key": key,
        "label": label or d.get("label") or _humanize(key),
        "value": value,
        "unit": unit if unit is not None else d.get("unit", ""),
        "direction": direction or d.get("direction", "higher"),
        "decimals": d.get("decimals", 2) if decimals is None else decimals,
        "primary": d.get("primary", 1 if label is None else 0) if primary is None else int(primary),
        "source": source,
        "raw_text": raw_text if raw_text is not None else (None if value is None else str(value)),
        "confidence": confidence,
        "state": state,
    }


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_aimlabs_json(path: str | Path) -> dict:
    path = Path(path)
    import json

    raw = json.loads(path.read_text(encoding="utf-8"))
    meta = raw.get("metaData") or {}
    if meta.get("taskCompleted") is False:
        raise ValueError("task not completed")
    task = str(raw.get("taskName") or raw.get("taskId") or "").strip()
    if not task:
        raise ValueError("missing task name")
    started_ms = _num(raw.get("startedAt"))
    ended_ms = _num(raw.get("endedAt"))
    if ended_ms is None:
        raise ValueError("missing endedAt")
    end_dt = timeutil.local_dt_from_epoch(ended_ms)
    start_dt = timeutil.local_dt_from_epoch(started_ms) if started_ms is not None else None
    play_ms = _num(raw.get("playDuration"))
    dur_ms = _num(raw.get("duration"))
    duration_ms = int(play_ms) if play_ms is not None else (int(dur_ms * 1000) if dur_ms is not None else None)
    score = _num(raw.get("score"))
    source = "aimlabs_json"
    metrics: list[dict] = [make_metric("score", score, source=source, state="confirmed" if score is not None else "missing")]
    perf = raw.get("performanceData") or {}
    used: set[str] = set()
    for raw_key, mapped in AIMLABS_MAP.items():
        if raw_key in perf:
            value = _num(perf.get(raw_key))
            if value is not None:
                metrics.append(make_metric(mapped, value, source=source))
                used.add(raw_key)
    if "misses" not in {m["key"] for m in metrics}:
        shots = _num(perf.get("shotsTotal"))
        hits = _num(perf.get("hitsTotal"))
        if shots is not None and hits is not None:
            metrics.append(make_metric("misses", max(0.0, shots - hits), source=source))
    for raw_key, value in perf.items():
        if raw_key in used or raw_key in AIMLABS_MAP:
            continue
        val = _num(value)
        if val is None:
            continue
        bucket = bool(re.match(r"^(accB|rtB)\d+$", raw_key))
        metrics.append(
            make_metric(
                "x_" + raw_key,
                val,
                source=source,
                label=_humanize(raw_key),
                unit="毫秒" if raw_key.startswith("rtB") else ("%" if raw_key.startswith("accB") else ""),
                primary=not bucket,
            )
        )
    stem = path.stem
    uid = "aimlabs:replay:" + stem
    config = {
        "input_device": ", ".join(map(str, raw.get("inputDevice") or [])),
        "mode": raw.get("modeId") or raw.get("mode") or "",
        "task_id": raw.get("taskId") or "",
        "app_version": raw.get("appVersion") or "",
        "category": "Aimlabs",
    }
    return {
        "uid": uid,
        "external_key": uid,
        "game": "aimlabs",
        "project": task,
        "started_at": timeutil.iso_local(start_dt) if start_dt else None,
        "ended_at": timeutil.iso_local(end_dt),
        "local_date": timeutil.local_date(end_dt),
        "local_offset": end_dt.strftime("%z"),
        "duration_ms": duration_ms,
        "score": score,
        "score_state": "confirmed" if score is not None else "missing",
        "metrics": metrics,
        "config": config,
        "source": source,
        "source_ref": str(path),
    }


KOVA_FILENAME_RE = re.compile(
    r"^(?P<name>.+) - (?P<mode>[^-]+?) - (?P<date>\d{4}\.\d{2}\.\d{2})-(?P<time>\d{2}\.\d{2}\.\d{2}) Stats\.csv$",
    re.IGNORECASE,
)


def _parse_clock(s: str) -> tuple[int, int, int, int] | None:
    m = re.match(r"^(\d{1,2}):(\d{2}):(\d{2})(?:\.(\d+))?$", (s or "").strip())
    if not m:
        return None
    frac = m.group(4) or "0"
    us = int((frac + "000000")[:6])
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), us


def _float(s: Any) -> float | None:
    if s is None:
        return None
    s = str(s).strip().lower()
    if s.endswith("s"):
        s = s[:-1]
    try:
        return float(s)
    except ValueError:
        return None


def parse_kovaaks_csv(path: str | Path) -> dict:
    path = Path(path)
    m = KOVA_FILENAME_RE.match(path.name)
    if not m:
        raise ValueError("filename does not match Kovaak's stats pattern")
    scenario = m.group("name").strip()
    mode = m.group("mode").strip()
    date_bits = [int(x) for x in m.group("date").split(".")]
    time_bits = [int(x) for x in m.group("time").split(".")]
    end_dt = timeutil.local_dt_from_naive(*date_bits, *time_bits)
    scenario_secs = re.search(r"\((\d+)\s*sec\)", scenario, re.I)
    duration_secs = float(scenario_secs.group(1)) if scenario_secs else None
    rows: list[dict[str, Any]] = []
    footer: dict[str, str] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            kill = (row.get("Kill #") or "").strip()
            if kill.isdigit():
                rows.append(row)
            elif kill:
                label = kill.rstrip(":").strip()
                footer[label] = (row.get("Timestamp") or "").strip()
    first_clock = _parse_clock(rows[0].get("Timestamp", "")) if rows else None
    start_dt = None
    if first_clock:
        hh, mm, ss, us = first_clock
        start_dt = timeutil.local_dt_from_naive(end_dt.year, end_dt.month, end_dt.day, hh, mm, ss, us)
        if start_dt > end_dt + timedelta(seconds=2):
            start_dt -= timedelta(days=1)
    if duration_secs:
        start_dt = end_dt - timedelta(seconds=duration_secs)
        duration_ms = int(duration_secs * 1000)
    else:
        duration_ms = int((end_dt - start_dt).total_seconds() * 1000) if start_dt else int((_float(footer.get("Duration")) or 0) * 1000) or None
    kills = len(rows)
    shots = 0.0
    hits = 0.0
    damage = 0.0
    damage_possible = 0.0
    ttk_values: list[float] = []
    over_shots = 0.0
    for row in rows:
        shots += _float(row.get("Shots")) or 0.0
        hits += _float(row.get("Hits")) or 0.0
        damage += _float(row.get("Damage Done")) or 0.0
        damage_possible += _float(row.get("Damage Possible")) or 0.0
        over_shots += _float(row.get("OverShots")) or 0.0
        t = _float(row.get("TTK"))
        if t is not None:
            ttk_values.append(t)
    source = "kovaaks_csv"
    # KovaaK's writes the official round score in the CSV footer (`Score:,67.919189`).
    # Read it from there instead of guessing from a screenshot. A real 0.0 is valid;
    # missing/empty/non-numeric/negative values stay unknown.
    raw_score = footer.get("Score")
    score = _float(raw_score) if raw_score is not None else None
    if score is not None and (not math.isfinite(score) or score < 0):
        score = None
    score_state = "confirmed" if score is not None else "missing"
    score_raw = f"Score: {raw_score.strip()}" if score is not None and raw_score is not None else None
    metrics = [make_metric("score", score, source=source, state=score_state, raw_text=score_raw)]
    metrics += [
        make_metric("kills", float(kills), source=source),
        make_metric("shots", shots, source=source),
        make_metric("hits", hits, source=source),
        make_metric("misses", max(0.0, shots - hits), source=source),
        make_metric("accuracy", (hits / shots * 100.0) if shots > 0 else None, source=source),
        make_metric("damage", damage, source=source),
        make_metric("damage_possible", damage_possible, source=source),
        make_metric("efficiency", (damage / damage_possible * 100.0) if damage_possible > 0 else None, source=source),
        make_metric("avg_kill_time", (sum(ttk_values) / len(ttk_values)) if ttk_values else None, source=source),
        make_metric("over_shots", over_shots, source=source),
    ]
    config: dict[str, Any] = {"category": "KovaaK's", "mode": mode}
    cfg_keys = {
        "Horiz Sens": "horizontal_sensitivity",
        "Vert Sens": "vertical_sensitivity",
        "Sens Scale": "sensitivity_scale",
        "DPI": "dpi",
        "FOV": "fov",
        "Resolution": "resolution",
        "Avg FPS": "average_fps",
        "Sens Increment": "sensitivity_increment",
    }
    for label, key in cfg_keys.items():
        val = footer.get(label)
        if val:
            n = _float(val)
            config[key] = n if n is not None else val
    uid = "kovaaks:stats:" + path.name
    return {
        "uid": uid,
        "external_key": uid,
        "game": "kovaaks",
        "project": scenario,
        "started_at": timeutil.iso_local(start_dt) if start_dt else None,
        "ended_at": timeutil.iso_local(end_dt),
        "local_date": timeutil.local_date(end_dt),
        "local_offset": end_dt.strftime("%z"),
        "duration_ms": duration_ms,
        "score": score,
        "score_state": score_state,
        "metrics": metrics,
        "config": config,
        "source": source,
        "source_ref": str(path),
        "mode": mode,
    }


def parse_kovaaks_shot_rows(path: str | Path) -> dict:
    """Read the per-kill rows of a KovaaK's Stats CSV without importing them.

    The normal importer only stores aggregate metrics.  AI review needs the
    original per-kill timing (kill timestamp, TTK, shots, hits) as evidence.
    This reader is deliberately read-only and tolerant: missing columns or a
    deleted file simply produce an empty/incomplete result for the caller to
    degrade from, never an exception about the whole round.
    """
    path = Path(path)
    rows: list[dict[str, Any]] = []
    footer: dict[str, str] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            kill = (row.get("Kill #") or "").strip()
            if kill.isdigit():
                clock = _parse_clock(row.get("Timestamp", ""))
                clock_secs = None
                if clock:
                    hh, mm, ss, us = clock
                    clock_secs = hh * 3600 + mm * 60 + ss + us / 1_000_000
                rows.append({
                    "kill_no": int(kill),
                    "clock_secs": clock_secs,
                    "clock_text": (row.get("Timestamp") or "").strip(),
                    "ttk_s": _float(row.get("TTK")),
                    "shots": _float(row.get("Shots")),
                    "hits": _float(row.get("Hits")),
                    "over_shots": _float(row.get("OverShots")),
                    "weapon": (row.get("Weapon") or "").strip(),
                })
            elif kill:
                label = kill.rstrip(":").strip()
                footer[label] = (row.get("Timestamp") or "").strip()
    start_clock = _parse_clock(footer.get("Challenge Start", ""))
    start_secs = None
    if start_clock:
        hh, mm, ss, us = start_clock
        start_secs = hh * 3600 + mm * 60 + ss + us / 1_000_000
    clock_rows = [r for r in rows if r["clock_secs"] is not None]
    if start_secs is None and clock_rows:
        start_secs = clock_rows[0]["clock_secs"]
    for row in rows:
        if row["clock_secs"] is None or start_secs is None:
            row["t_ms"] = None
            continue
        rel = row["clock_secs"] - start_secs
        while rel < -1.0:
            rel += 86400.0
        row["t_ms"] = int(round(rel * 1000))
    pause_raw = _float(footer.get("Pause Count"))
    return {
        "rows": rows,
        "footer": footer,
        "start_clock_secs": start_secs,
        "avg_fps": _float(footer.get("Avg FPS")),
        "fight_time_s": _float(footer.get("Fight Time")),
        "pause_count": int(pause_raw) if pause_raw is not None else None,
    }


def _steam_roots() -> list[Path]:
    roots: list[Path] = []
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam = Path(str(winreg.QueryValueEx(key, "SteamPath")[0]).replace("/", "\\"))
            if steam.is_dir():
                roots.append(steam)
    except OSError:
        pass
    for candidate in (Path(r"C:\Program Files (x86)\Steam"), Path(r"C:\SteamLibrary"), Path(r"D:\SteamLibrary"), Path(r"D:\steam")):
        if candidate.is_dir():
            roots.append(candidate)
    unique: list[Path] = []
    for r in roots:
        if r not in unique:
            unique.append(r)
    libraries = list(unique)
    for steam in unique:
        for vdf in (steam / "steamapps" / "libraryfolders.vdf", steam / "config" / "libraryfolders.vdf"):
            try:
                text = vdf.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for raw_path in re.findall(r'"path"\s+"([^"]+)"', text):
                p = Path(raw_path.replace("\\\\", "\\"))
                if p.is_dir() and p not in libraries:
                    libraries.append(p)
    return libraries


def discover_aimlabs_files(conn: sqlite3.Connection | None = None) -> list[Path]:
    roots: list[Path] = []
    custom = db.get_setting(conn, "aimlabs_replays_dir") if conn else None
    if custom:
        p = Path(custom).expanduser()
        roots += [p, p / "Users"] if (p / "Users").is_dir() else [p]
    local_low = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "AppData" / "LocalLow" / "Statespace" / "aimlab_tb"
    if local_low.is_dir():
        roots += list(local_low.glob("Users/*/Replay")) + [local_low / "Replay"]
    seen: list[Path] = []
    for root in roots:
        if not root or not root.is_dir():
            continue
        for p in sorted(root.glob("*.json")):
            if p not in seen:
                seen.append(p)
    return seen


def discover_kovaaks_files(conn: sqlite3.Connection | None = None) -> list[Path]:
    dirs: list[Path] = []
    custom = db.get_setting(conn, "kovaaks_stats_dir") if conn else None
    if custom and Path(custom).expanduser().is_dir():
        dirs.append(Path(custom).expanduser())
    for lib in _steam_roots():
        d = lib / "steamapps" / "common" / "FPSAimTrainer" / "FPSAimTrainer" / "stats"
        if d.is_dir() and d not in dirs:
            dirs.append(d)
    seen: list[Path] = []
    for d in dirs:
        for p in sorted(d.glob("* Stats.csv")):
            if p not in seen:
                seen.append(p)
    return seen


KOVAAKS_SCORE_BACKFILL_KEY = "kovaaks_scores_backfill_v1"


def backfill_kovaaks_scores(conn: sqlite3.Connection) -> dict:
    """Repair historical Kovaak's scores from each run's own Stats CSV footer.

    Old AimLog builds ignored the official footer ``Score`` and tried OCR instead,
    which could mistake the historical "Current High Score" for this round's
    score. The CSV wins over missing/placeholder/OCR values, but never over an
    explicit user-entered score (metrics.source == 'user').
    """
    stats = {"updated": 0, "already_ok": 0, "skipped_manual": 0, "unresolved": 0, "details": []}
    rows = conn.execute(
        """
        SELECT r.id, r.source_ref, r.score AS round_score, r.score_state,
               m.value AS metric_value, m.state AS metric_state, m.source AS metric_source
        FROM rounds r JOIN metrics m ON m.round_id = r.id AND m.key = 'score'
        WHERE r.game = 'kovaaks' AND r.source = 'kovaaks_csv'
        ORDER BY r.id
        """
    ).fetchall()
    for r in rows:
        if r["metric_source"] == "user":
            stats["skipped_manual"] += 1
            continue
        try:
            parsed = parse_kovaaks_csv(r["source_ref"] or "")
        except (OSError, ValueError, TypeError):
            stats["unresolved"] += 1
            continue
        score = parsed.get("score")
        if parsed.get("score_state") != "confirmed" or score is None:
            stats["unresolved"] += 1
            continue
        try:
            same = (
                r["score_state"] == "confirmed"
                and r["metric_state"] == "confirmed"
                and r["metric_source"] == "kovaaks_csv"
                and r["round_score"] is not None
                and r["metric_value"] is not None
                and abs(float(r["round_score"]) - score) < 1e-9
                and abs(float(r["metric_value"]) - score) < 1e-9
            )
        except (TypeError, ValueError):
            same = False
        if same:
            stats["already_ok"] += 1
            continue
        now = timeutil.utc_now_iso()
        old_score = r["round_score"] if r["round_score"] is not None else r["metric_value"]
        old_note = "None" if old_score is None else f"{old_score} ({r['metric_source']}/{r['metric_state']})"
        score_meta = next((m for m in parsed["metrics"] if m.get("key") == "score"), {})
        conn.execute(
            """
            UPDATE metrics SET value=?, value_text=?, source='kovaaks_csv', raw_text=?, confidence=NULL,
                               state='confirmed', updated_at=?
            WHERE round_id=? AND key='score'
            """,
            (score, score_meta.get("value_text"), score_meta.get("raw_text"), now, r["id"]),
        )
        conn.execute(
            "UPDATE rounds SET score=?, score_state='confirmed', updated_at=? WHERE id=?",
            (score, now, r["id"]),
        )
        db.log_change(conn, r["id"], "score", old_note, score, "kovaaks_csv_repair")
        db.recompute_status(conn, r["id"])
        stats["updated"] += 1
        stats["details"].append({"round_id": int(r["id"]), "old": old_score, "new": score})
    conn.commit()
    return stats


def scan_and_import(conn: sqlite3.Connection, *, force: bool = False) -> dict:
    summary = {"inserted": 0, "existing": 0, "errors": [], "scanned": 0}
    files: list[tuple[str, Path]] = []
    files += [("aimlabs", p) for p in discover_aimlabs_files(conn)]
    files += [("kovaaks", p) for p in discover_kovaaks_files(conn)]
    for game, path in files:
        summary["scanned"] += 1
        ref = str(path.resolve())
        already = conn.execute(
            "SELECT 1 FROM imports WHERE source = ? AND source_ref = ?", (game, ref)
        ).fetchone()
        if already and not force:
            continue
        try:
            data = parse_aimlabs_json(path) if game == "aimlabs" else parse_kovaaks_csv(path)
            round_id, inserted = db.insert_round(conn, data)
            conn.execute(
                """
                INSERT INTO imports(source, source_ref, path, round_id, status, imported_at)
                VALUES(?, ?, ?, ?, ?, ?)
                ON CONFLICT(source, source_ref) DO UPDATE SET round_id=excluded.round_id, status=excluded.status, imported_at=excluded.imported_at
                """,
                (game, ref, str(path), round_id, "inserted" if inserted else "existing", timeutil.utc_now_iso()),
            )
            if inserted:
                summary["inserted"] += 1
            else:
                summary["existing"] += 1
            conn.commit()
        except Exception as exc:  # malformed/new game revisions must not break the scanner
            summary["errors"].append({"file": str(path), "error": str(exc)})
            conn.rollback()
            conn.execute(
                """
                INSERT INTO imports(source, source_ref, path, round_id, status, imported_at)
                VALUES(?, ?, ?, NULL, 'error', ?)
                ON CONFLICT(source, source_ref) DO UPDATE SET status='error', imported_at=excluded.imported_at
                """,
                (game, ref, str(path), timeutil.utc_now_iso()),
            )
            conn.commit()
    if db.get_setting(conn, KOVAAKS_SCORE_BACKFILL_KEY) != "1":
        try:
            summary["repaired"] = backfill_kovaaks_scores(conn)
            db.set_setting(conn, KOVAAKS_SCORE_BACKFILL_KEY, "1")
            conn.commit()
        except Exception as exc:
            conn.rollback()
            summary["errors"].append({"file": "kovaaks score backfill", "error": str(exc)})
    # 局内表现是补充证据，回填失败绝不能让对局导入失败。正常扫描只补新对局和
    # 还没出现的文件；强制扫描才会重试已报错/对账不通过的快照。
    try:
        summary["performance"] = performance.sync_due_performances(conn, force=force)
    except Exception as exc:
        conn.rollback()
        summary["errors"].append({"file": "kovaaks performance backfill", "error": str(exc)})
    return summary
