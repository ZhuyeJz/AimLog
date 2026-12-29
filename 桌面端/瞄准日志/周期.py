"""自然周期与“最高/最低录像”的共同口径。

周期一律按对局已有的 ``local_date`` 划分：日=自然日，周=周一到周日，月=自然月。
这里只做 SQLite 范围内的确定性计算，不读录像、不访问网络。
"""
from __future__ import annotations

import calendar
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from typing import Any, Iterable

from . import 时间工具 as timeutil

PERIOD_TYPES = ("day", "week", "month")
PERIOD_LABELS = {"day": "日", "week": "周", "month": "月"}
PERIOD_NAMES = {"day": "日报", "week": "周报", "month": "月报"}
# 与裁片队列的等待窗口一致：超过这个时长仍无录像的局不再视为“等待该局录像”。
VIDEO_PENDING_HOURS = 72


def parse_date(value: str | date | None) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value or "")[:10])


def period_bounds(period_type: str, anchor: date | str) -> tuple[date, date]:
    d = parse_date(anchor)
    if period_type == "day":
        return d, d
    if period_type == "week":
        start = d - timedelta(days=d.weekday())
        return start, start + timedelta(days=6)
    if period_type == "month":
        start = d.replace(day=1)
        return start, start.replace(day=calendar.monthrange(start.year, start.month)[1])
    raise ValueError("unknown period type")


def period_start_for(period_type: str, anchor: date | str) -> str:
    return period_bounds(period_type, anchor)[0].isoformat()


def period_from_start(period_type: str, period_start: str | date) -> dict[str, Any]:
    if period_type not in PERIOD_TYPES:
        raise ValueError("unknown period type")
    start, end = period_bounds(period_type, period_start)
    if parse_date(period_start) != start:
        raise ValueError("period_start is not the start of this period")
    return {
        "period_type": period_type,
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "label": period_label(period_type, start, end),
    }


def period_label(period_type: str, start: date | str, end: date | str | None = None) -> str:
    s = parse_date(start)
    if end is None and period_type in ("week", "month"):
        _, e = period_bounds(period_type, s)
        end = e
    e = parse_date(end) if end is not None else s
    if period_type == "day":
        return f"{s.month}月{s.day}日"
    if period_type == "week":
        if s.year == e.year:
            return f"{s.year}年{s.month}月{s.day}日–{e.month}月{e.day}日"
        return f"{s.isoformat()} 至 {e.isoformat()}"
    return f"{s.year}年{s.month}月"


def latest_closed_period(period_type: str, today: date | str | None = None) -> dict[str, Any]:
    t = parse_date(today) if today else timeutil.now_local().date()
    if period_type == "day":
        anchor = t - timedelta(days=1)
    elif period_type == "week":
        anchor = t - timedelta(days=t.weekday() + 7)
    elif period_type == "month":
        anchor = t.replace(day=1) - timedelta(days=1)
    else:
        raise ValueError("unknown period type")
    start, _ = period_bounds(period_type, anchor)
    return period_from_start(period_type, start)


def month_week_buckets(start: date | str, end: date | str | None = None) -> list[tuple[date, date]]:
    """把一个月切成与自然周相交的桶；首尾桶只包含本月内的日期。"""
    s = parse_date(start)
    e = parse_date(end) if end is not None else period_bounds("month", s)[1]
    out: list[tuple[date, date]] = []
    cur = s
    while cur <= e:
        w_end = cur + timedelta(days=6 - cur.weekday())
        stop = min(w_end, e)
        out.append((cur, stop))
        cur = stop + timedelta(days=1)
    return out


def _pick_best(rows: list[sqlite3.Row]) -> sqlite3.Row:
    return sorted(rows, key=lambda r: (-float(r["score"]), str(r["ended_at"] or ""), int(r["id"])))[0]


def _pick_worst(rows: list[sqlite3.Row]) -> sqlite3.Row:
    return sorted(rows, key=lambda r: (float(r["score"]), str(r["ended_at"] or ""), int(r["id"])))[0]


def _candidate_rows(conn: sqlite3.Connection, project_id: int | None = None) -> list[sqlite3.Row]:
    sql = """
        SELECT r.id, r.project_id, r.local_date, r.ended_at, r.score,
               p.name AS project_name, p.game AS game
        FROM rounds r JOIN projects p ON p.id = r.project_id
        WHERE r.video_state = 'available' AND r.score_state = 'confirmed' AND r.score IS NOT NULL
    """
    args: list[Any] = []
    if project_id is not None:
        sql += " AND r.project_id = ?"
        args.append(int(project_id))
    sql += " ORDER BY r.project_id, r.local_date, r.ended_at, r.id"
    return conn.execute(sql, args).fetchall()


def _round_ref(r: sqlite3.Row | None) -> dict[str, Any] | None:
    if r is None:
        return None
    return {
        "round_id": int(r["id"]), "score": float(r["score"]),
        "ended_at": r["ended_at"], "local_date": r["local_date"],
    }


def pending_video_rounds(conn: sqlite3.Connection, *, now=None) -> list[sqlite3.Row]:
    """仍可能在等待裁片出视频的 ``video_state='none'`` 对局。

    口径与裁片队列 ``录制.CaptureManager._process_recent_rounds`` 对齐：只看最近
    ``VIDEO_PENDING_HOURS`` 小时内结束且尚未到现在的局，并且必须有覆盖这局的
    ``capture_sessions`` 录制会话（开始不晚于对局开始 + 3 秒，结束不早于对局结束；
    仍在录制的会话按当前时间算）。没有录制会话的历史/导入局不属于待处理，
    它们不会突然产生录像；等裁片失败或找不到源时 ``录制`` 会把状态标为
    ``missing``，这里也就自然不再算待处理。
    """
    current = now or timeutil.now_local()
    lower = current - timedelta(hours=VIDEO_PENDING_HOURS)
    rows = conn.execute(
        """
        SELECT r.id, r.project_id, r.local_date, r.started_at, r.ended_at, r.game
        FROM rounds r
        WHERE r.video_state = 'none' AND r.ended_at IS NOT NULL
          AND r.ended_at >= ?
        ORDER BY r.ended_at, r.id
        """,
        (lower.date().isoformat(),),
    ).fetchall()
    sessions_cache: dict[str, list[sqlite3.Row]] = {}
    pending: list[sqlite3.Row] = []
    for r in rows:
        end_dt = timeutil.parse_iso(r["ended_at"])
        if not end_dt or end_dt > current or end_dt < lower:
            continue
        game = r["game"]
        sessions = sessions_cache.get(game)
        if sessions is None:
            sessions = conn.execute(
                "SELECT started_at, ended_at FROM capture_sessions WHERE game = ?", (game,)
            ).fetchall()
            sessions_cache[game] = sessions
        start_dt = timeutil.parse_iso(r["started_at"]) or end_dt
        for s in sessions:
            s_start = timeutil.parse_iso(s["started_at"])
            if not s_start:
                continue
            s_end = timeutil.parse_iso(s["ended_at"]) if s["ended_at"] else current
            if s_end and s_start <= start_dt + timedelta(seconds=3) and s_end >= end_dt:
                pending.append(r)
                break
    return pending


def pending_project_ids(conn: sqlite3.Connection, *, now=None) -> set[int]:
    """还有对局在等待裁片出视频的项目 id 集合。"""
    return {int(r["project_id"]) for r in pending_video_rounds(conn, now=now)}


def extrema_for_period(conn: sqlite3.Connection, project_id: int, period_type: str,
                       period_start: str | date) -> dict[str, Any]:
    """指定项目、指定周期里有录像的已确认最高/最低分（全精度）。"""
    info = period_from_start(period_type, period_start)
    rows = [
        r for r in _candidate_rows(conn, int(project_id))
        if str(r["local_date"]) >= info["period_start"] and str(r["local_date"]) <= info["period_end"]
    ]
    return {
        **info,
        "project_id": int(project_id),
        "best": _round_ref(_pick_best(rows)) if rows else None,
        "worst": _round_ref(_pick_worst(rows)) if rows else None,
        "available_rounds": len(rows),
    }


def extrema_index(conn: sqlite3.Connection, period_types: Iterable[str] | None = None,
                  now=None) -> dict[str, Any]:
    """计算启用的各周期各项目的入选局。

    返回 ``items``（每个项目每个周期一条）和 ``reasons``（对局 id → 保留原因）。
    同一局可同时是日/周/月的最高或最低；原因去重，不复制录像。
    """
    types = [t for t in (period_types if period_types is not None else PERIOD_TYPES) if t in PERIOD_TYPES]
    if isinstance(now, date) and not hasattr(now, "date"):
        today = now
    else:
        today = (now or timeutil.now_local()).date()
    grouped: dict[tuple[int, str, str], list[sqlite3.Row]] = defaultdict(list)
    meta: dict[int, tuple[str, str]] = {}
    for r in _candidate_rows(conn):
        pid = int(r["project_id"])
        meta[pid] = (r["project_name"], r["game"])
        for pt in types:
            grouped[(pid, pt, period_start_for(pt, r["local_date"]))].append(r)
    items: list[dict[str, Any]] = []
    reasons: dict[int, list[str]] = defaultdict(list)
    for (pid, pt, start), rows in grouped.items():
        info = period_from_start(pt, start)
        best, worst = _pick_best(rows), _pick_worst(rows)
        name, game = meta[pid]
        best_ref, worst_ref = _round_ref(best), _round_ref(worst)
        items.append({
            **info, "project_id": pid, "project_name": name, "game": game,
            "best": best_ref, "worst": worst_ref,
            "closed": parse_date(info["period_end"]) < today,
        })
        for kind, r in (("best", best), ("worst", worst)):
            reason = f"{pt}_{kind}"
            if reason not in reasons[int(r["id"])]:
                reasons[int(r["id"])].append(reason)
    items.sort(key=lambda x: (x["project_id"], x["period_type"], x["period_start"]))
    return {"items": items, "reasons": dict(reasons)}


def record_breakthroughs(conn: sqlite3.Connection, *, game: str | None = None) -> list[dict[str, Any]]:
    """全部已确认分数的历史最高分突破点（历史 PB 口径的公共实现）。

    与 ``分析._pbs_in_period(conn, None, "0000-01-01", "9999-12-31")`` 共用同一口径：
    按 ended_at、id 升序扫描**全部** ``score_state='confirmed'`` 且分数非空的局
    （同 ended_at 小 id 在前）；以项目为组，第一个分数就是首条纪录，之后只有严格
    大于此前最高分才算新突破，同分不算。未确认/缺分数的局不参与，不同项目/游戏互不影响。
    返回按 ended_at、id 升序的列表；录像是否仍在只由 ``video_state``/``video_available``
    表示，不参与“是否破纪录”的判断。``分析._pbs_in_period`` 用于总结页“新纪录”展示时
    按同一口径倒序（最新突破在前），两者的命中集合与计数一致、仅返回顺序不同；
    保留/清理始终使用本函数的升序名单。
    """
    sql = """
        SELECT r.id, r.project_id, r.local_date, r.ended_at, r.score, r.video_state,
               p.name AS project_name, p.game AS game
        FROM rounds r JOIN projects p ON p.id = r.project_id
        WHERE r.score_state = 'confirmed' AND r.score IS NOT NULL
    """
    args: list[Any] = []
    if game:
        sql += " AND r.game = ?"
        args.append(game)
    sql += " ORDER BY r.ended_at, r.id"
    rows = conn.execute(sql, args).fetchall()
    prior: dict[int, float] = {}
    items: list[dict[str, Any]] = []
    for r in rows:
        pid = int(r["project_id"])
        score = float(r["score"])
        baseline = prior.get(pid, float("-inf"))
        is_record = score > baseline
        prior[pid] = max(baseline, score)
        if not is_record:
            continue
        available = r["video_state"] == "available"
        items.append({
            "project_id": pid,
            "project_name": r["project_name"],
            "game": r["game"],
            "round_id": int(r["id"]),
            "score": score,
            "previous_best": None if baseline == float("-inf") else baseline,
            "ended_at": r["ended_at"],
            "local_date": r["local_date"],
            "video_state": r["video_state"],
            "video_available": available,
        })
    return items


def first_record_ids(conn: sqlite3.Connection) -> set[int]:
    """每个项目“首条纪录”的对局 id（与 ``record_breakthroughs`` 同一口径）。

    只看已确认且分数非空的局，按项目分组、``ended_at, id`` 升序取第一条；
    未确认/缺分数的局不参与，不同项目/游戏互不影响。首条纪录在保留规则里仍属于
    ``pb_breakthrough``，界面单独标为「首次纪录」；之后的局只有严格超过此前最高分
    才算「突破」。本函数只做展示归类，不改变保留/清理判定。
    """
    rows = conn.execute(
        """
        SELECT id, project_id FROM rounds
        WHERE score_state = 'confirmed' AND score IS NOT NULL
        ORDER BY project_id, ended_at, id
        """
    ).fetchall()
    first: dict[int, int] = {}
    for r in rows:
        first.setdefault(int(r["project_id"]), int(r["id"]))
    return set(first.values())


def breakthrough_index(conn: sqlite3.Connection) -> dict[str, Any]:
    """每个项目的“历史最高分突破”及其可保留原因。

    以项目为组，按 ended_at、id 升序扫描**全部**已确认且分数非空的局：第一个分数
    即首条纪录（score=0 也算），之后只有严格大于此前最高分才算突破，同分不算；
    未确认/缺分数的局不参与，不同项目/游戏互不影响。

    无录像或录像已清理的旧纪录仍然是后续是否破纪录的基线（``items`` 中
    ``video_available`` 为 False），但只有当前仍有录像的突破局才进入 ``reasons``。
    返回的 ``reasons`` 只使用 ``pb_breakthrough`` 这一种原因，便于与其他规则合并去重。
    """
    items = record_breakthroughs(conn)
    reasons = {x["round_id"]: ["pb_breakthrough"] for x in items if x["video_available"]}
    return {"items": items, "reasons": reasons}


def daily_best_index(conn: sqlite3.Connection) -> dict[str, Any]:
    """每个项目每个自然日的“每日最佳”及其可保留原因（只保留最高，不含最低）。

    选局口径与走势图 ``分析.trend(conn, project_id, 'score', 'all')['daily_best']``
    一致：在**全部** ``score_state='confirmed'`` 且分数非空的局中按 local_date 取最高分，
    同分取 ended_at、id 最早的一局；pending/missing 不参与，项目/日期互不影响。

    只有这唯一一局当前 ``video_state='available'`` 时才进入 ``reasons``
    （``daily_best_lock``）。如果当天最高分那局没有录像或已被清理，则该天不产生锁定，
    绝不会用当天较低分的录像顶替。``items`` 保留全部每日最佳并带 ``video_available``。
    """
    rows = conn.execute(
        """
        SELECT r.id, r.project_id, r.local_date, r.ended_at, r.score, r.video_state,
               p.name AS project_name, p.game AS game
        FROM rounds r JOIN projects p ON p.id = r.project_id
        WHERE r.score_state = 'confirmed' AND r.score IS NOT NULL
        ORDER BY r.project_id, r.local_date, r.ended_at, r.id
        """
    ).fetchall()
    grouped: dict[tuple[int, str], list[sqlite3.Row]] = defaultdict(list)
    meta: dict[int, tuple[str, str]] = {}
    for r in rows:
        pid = int(r["project_id"])
        meta[pid] = (r["project_name"], r["game"])
        grouped[(pid, str(r["local_date"]))].append(r)
    items: list[dict[str, Any]] = []
    reasons: dict[int, list[str]] = {}
    for (pid, day), group in grouped.items():
        best = _pick_best(group)
        ref = _round_ref(best)
        name, game = meta[pid]
        available = best["video_state"] == "available"
        items.append({
            "project_id": pid,
            "project_name": name,
            "game": game,
            "local_date": day,
            "best": ref,
            "round_id": ref["round_id"],
            "score": ref["score"],
            "ended_at": ref["ended_at"],
            "video_available": available,
        })
        if available:
            reasons[int(best["id"])] = ["daily_best_lock"]
    items.sort(key=lambda x: (x["project_id"], x["local_date"]))
    return {"items": items, "reasons": reasons}


def merge_reasons(*groups: Iterable[str]) -> list[str]:
    out: list[str] = []
    for group in groups:
        for value in group:
            if value and value not in out:
                out.append(value)
    return out
