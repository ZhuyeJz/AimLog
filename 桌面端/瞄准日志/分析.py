from __future__ import annotations

import json
import sqlite3
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from . import 数据库 as db, 周期 as periods, 导入 as importer, 时间工具 as timeutil

GAME_LABELS = {"aimlabs": "Aimlabs", "kovaaks": "KovaaK's"}
PERIOD_LABELS = {"day": "日", "week": "周", "month": "月", "year": "年"}

# 目标类型 → 统计周期。旧的 project_score / project_metric 继续保留“历史最佳/最高”的语义，
# 但展示在「本周目标」模块中；带 daily_ 前缀的是日目标，按自然日统计。
GOAL_PERIOD = {
    "weekly_count": "week",
    "weekly_minutes": "week",
    "project_score": "week",
    "weekly_avg_score": "week",
    "project_metric": "week",
    "daily_count": "day",
    "daily_minutes": "day",
    "daily_score": "day",
    "daily_avg_score": "day",
    "daily_accuracy": "day",
    "daily_avg_accuracy": "day",
    "daily_metric": "day",
}
GOAL_KINDS = tuple(GOAL_PERIOD)
GOAL_PROJECT_KINDS = {"project_score", "weekly_avg_score", "project_metric", "daily_score", "daily_avg_score",
                      "daily_metric", "daily_accuracy", "daily_avg_accuracy"}
GOAL_DEFAULT_TITLES = {
    "weekly_count": "本周训练局数",
    "weekly_minutes": "本周训练分钟",
    "project_score": "项目最高分",
    "weekly_avg_score": "本周项目平均分",
    "project_metric": "项目指标",
    "daily_count": "今日训练局数",
    "daily_minutes": "今日训练分钟",
    "daily_score": "今日项目最高分",
    "daily_avg_score": "今日项目平均分",
    "daily_accuracy": "项目最高命中率",
    "daily_avg_accuracy": "项目平均命中率",
    "daily_metric": "今日项目指标",
}


def _json(raw: str | None, fallback: Any) -> Any:
    try:
        return json.loads(raw) if raw else fallback
    except (TypeError, ValueError):
        return fallback


def metric_meta(key: str) -> dict[str, Any]:
    d = importer.METRIC_DEFS.get(key, {})
    return {
        "key": key,
        "label": d.get("label") or key,
        "unit": d.get("unit", ""),
        "direction": d.get("direction", "higher"),
        "decimals": d.get("decimals", 2),
    }


def compute_extrema(conn: sqlite3.Connection) -> tuple[set[int], set[int]]:
    """Current highest / lowest video-bearing confirmed score per project.

    Ties keep the earliest completed round; a single round can be both.
    Rounds without a playable video or without a confirmed score never participate.
    """
    rows = conn.execute(
        """
        SELECT id, project_id, score, ended_at FROM rounds
        WHERE video_state = 'available' AND score_state = 'confirmed' AND score IS NOT NULL
        ORDER BY project_id, ended_at, id
        """
    ).fetchall()
    by_project: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        by_project[int(r["project_id"])].append(r)
    highs: set[int] = set()
    lows: set[int] = set()
    for group in by_project.values():
        ordered = sorted(group, key=lambda r: (float(r["score"]), r["ended_at"] or "", r["id"]))
        lows.add(int(ordered[0]["id"]))
        best = sorted(group, key=lambda r: (-float(r["score"]), r["ended_at"] or "", r["id"]))[0]
        highs.add(int(best["id"]))
    return highs, lows


def hydrate_rounds(conn: sqlite3.Connection, rows: list[sqlite3.Row], *, with_extrema: bool = True) -> list[dict]:
    if not rows:
        return []
    ids = [int(r["id"]) for r in rows]
    placeholders = ",".join("?" * len(ids))
    mrows = conn.execute(
        f"SELECT * FROM metrics WHERE round_id IN ({placeholders}) ORDER BY round_id, key", ids
    ).fetchall()
    metrics_by: dict[int, dict[str, dict]] = defaultdict(dict)
    for m in mrows:
        metrics_by[int(m["round_id"])][m["key"]] = {
            "key": m["key"],
            "label": m["label"],
            "value": m["value"],
            "value_text": m["value_text"],
            "unit": m["unit"],
            "direction": m["direction"],
            "decimals": m["decimals"],
            "primary": bool(m["primary_metric"]),
            "source": m["source"],
            "raw_text": m["raw_text"],
            "confidence": m["confidence"],
            "state": m["state"],
        }
    highs, lows = compute_extrema(conn) if with_extrema else (set(), set())
    first_records = periods.first_record_ids(conn) if with_extrema else set()
    pending_projects = periods.pending_project_ids(conn)
    out: list[dict] = []
    for r in rows:
        d = dict(r)
        d["game_label"] = GAME_LABELS.get(d.get("game"), d.get("game"))
        d["project_name"] = d.get("project_name") or d.get("name") or ""
        d["metrics"] = metrics_by.get(int(r["id"]), {})
        d["tags"] = _json(d.get("tags"), [])
        d["config"] = _json(d.get("config"), {})
        d["auto_keep"] = []
        if int(r["project_id"]) in pending_projects:
            # 该项目还有对局在等待裁片出视频：所有自动保留类标签先不显示，等这批视频
            # 全部处理完、retention.apply 重算后再一次显示。这里只藏展示，不改库，
            # 也不影响保留/清理判定（避免等待期间误删本来受保护的旧录像）。
            d["period_keep"] = []
            d["extra_keep"] = []
            d["is_best"] = False
            d["is_worst"] = False
        else:
            if int(r["id"]) in highs:
                d["auto_keep"].append("best")
            if int(r["id"]) in lows:
                d["auto_keep"].append("worst")
            # auto_keep 列保存的是上次 apply 的原因列表；这里拆出周期极值与“额外长期保留”，
            # 再把动态 best/worst 与它们合并去重，供对局详情/标签显示（只是派生展示，不改库）。
            stored_keep = _json(r["auto_keep"], []) if "auto_keep" in r.keys() else []
            if not isinstance(stored_keep, list):
                stored_keep = []
            period_keep = list(dict.fromkeys(x for x in stored_keep if str(x).startswith(("day_", "week_", "month_"))))
            extra_keep = list(dict.fromkeys(x for x in stored_keep if x in ("pb_breakthrough", "daily_best_lock")))
            d["period_keep"] = period_keep
            d["extra_keep"] = extra_keep
            d["auto_keep"] = [x for x in dict.fromkeys([*d["auto_keep"], *period_keep, *extra_keep])]
            d["is_best"] = "best" in d["auto_keep"]
            d["is_worst"] = "worst" in d["auto_keep"]
        # 首条已确认分数仍是 pb_breakthrough 保留原因；界面据此把它显示为「首次纪录」，
        # 后续真正刷新最高分的局才显示「突破」（纯展示派生，不改变保留/清理规则）。
        d["is_first_record"] = int(r["id"]) in first_records
        d["favorite"] = bool(d.get("pinned"))
        d["score_value"] = d["score"] if d.get("score_state") == "confirmed" else None
        out.append(d)
    return out


def query_rounds(conn: sqlite3.Connection, *, game: str | None = None, project_id: int | None = None,
                 since: str | None = None, until: str | None = None, status: str | None = None,
                 tag: str | None = None, limit: int | None = None) -> list[dict]:
    sql = "SELECT r.*, p.name AS project_name, p.game AS game FROM rounds r JOIN projects p ON p.id = r.project_id WHERE 1=1"
    args: list[Any] = []
    if game:
        sql += " AND r.game = ?"
        args.append(game)
    if project_id:
        sql += " AND r.project_id = ?"
        args.append(project_id)
    if since:
        sql += " AND r.local_date >= ?"
        args.append(since)
    if until:
        sql += " AND r.local_date <= ?"
        args.append(until)
    if status:
        sql += " AND r.status = ?"
        args.append(status)
    if tag:
        sql += " AND r.tags LIKE ?"
        args.append(f'%"{tag}"%')
    sql += " ORDER BY r.ended_at DESC, r.id DESC"
    if limit:
        sql += " LIMIT ?"
        args.append(int(limit))
    rows = conn.execute(sql, args).fetchall()
    return hydrate_rounds(conn, rows)


def get_round(conn: sqlite3.Connection, round_id: int) -> dict | None:
    row = conn.execute(
        "SELECT r.*, p.name AS project_name, p.game AS game FROM rounds r JOIN projects p ON p.id = r.project_id WHERE r.id = ?",
        (round_id,),
    ).fetchone()
    if not row:
        return None
    d = hydrate_rounds(conn, [row])[0]
    d["changes"] = [
        dict(x) for x in conn.execute(
            "SELECT * FROM changes WHERE round_id = ? ORDER BY id DESC LIMIT 30", (round_id,)
        ).fetchall()
    ]
    return d


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _project_aggregate(rounds: list[dict]) -> list[dict]:
    by: dict[int, list[dict]] = defaultdict(list)
    for r in rounds:
        by[int(r["project_id"])].append(r)
    result = []
    for pid, rs in by.items():
        rs_sorted = sorted(rs, key=lambda x: x.get("ended_at") or "")
        scores = [float(x["score"]) for x in rs if x.get("score_state") == "confirmed" and x.get("score") is not None]
        accs = [
            float(x["metrics"]["accuracy"]["value"])
            for x in rs if x["metrics"].get("accuracy", {}).get("state") == "confirmed"
            and x["metrics"]["accuracy"].get("value") is not None
        ]
        scored = [x for x in rs_sorted if x.get("score_state") == "confirmed" and x.get("score") is not None]
        duration = sum((x.get("duration_ms") or 0) for x in rs)
        result.append(
            {
                "project_id": pid,
                "project_name": rs[0]["project_name"],
                "game": rs[0]["game"],
                "game_label": rs[0]["game_label"],
                "rounds": len(rs),
                "scored": len(scores),
                "duration_ms": duration,
                "best": max(scores) if scores else None,
                "median": _median(scores),
                "latest": scored[-1]["score"] if scored else None,
                "accuracy_median": _median(accs),
                "last_played": max((x.get("ended_at") or "" for x in rs), default=""),
                "best_round_id": max((x for x in rs if x.get("score_state") == "confirmed" and x.get("score") is not None), key=lambda x: (x["score"], x["ended_at"] or ""), default={}).get("id")
                if scores else None,
            }
        )
    return result


def list_projects(conn: sqlite3.Connection, game: str | None = None) -> list[dict]:
    rows = conn.execute(
        """
        SELECT p.id, p.game, p.name,
               COUNT(r.id) AS rounds, MAX(r.ended_at) AS last_played
        FROM projects p LEFT JOIN rounds r ON r.project_id = p.id
        {where}
        GROUP BY p.id ORDER BY last_played DESC NULLS LAST
        """.format(where="WHERE p.game = ?" if game else ""),
        (game,) if game else (),
    ).fetchall()
    projects = []
    for row in rows:
        d = dict(row)
        d["game_label"] = GAME_LABELS.get(d["game"], d["game"])
        projects.append(d)
    return projects


def get_metrics_for_project(conn: sqlite3.Connection, project_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT m.key, m.label, m.unit, m.direction, m.decimals, COUNT(*) AS n
        FROM metrics m JOIN rounds r ON r.id = m.round_id
        WHERE r.project_id = ? AND m.primary_metric = 1 AND m.state = 'confirmed' AND m.value IS NOT NULL
        GROUP BY m.key, m.label, m.unit, m.direction, m.decimals
        ORDER BY CASE m.key WHEN 'score' THEN 0 WHEN 'accuracy' THEN 1 ELSE 2 END, m.key
        """,
        (project_id,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["n"] = int(d["n"])
        out.append(d)
    if not any(x["key"] == "score" for x in out):
        # Keep score selectable even when no confirmed score exists yet.
        meta = metric_meta("score")
        meta["n"] = 0
        out.insert(0, meta)
    return out


def overview(conn: sqlite3.Connection, game: str | None = None, today: date | None = None) -> dict:
    today = today or timeutil.now_local().date()
    today_s = today.isoformat()
    week_s, week_e = timeutil.week_bounds(today)
    all_rows = query_rounds(conn, game=game)
    today_rows = [r for r in all_rows if r["local_date"] == today_s]
    week_rows = [r for r in all_rows if week_s.isoformat() <= r["local_date"] <= week_e.isoformat()]
    p_agg = _project_aggregate(all_rows)
    recent = all_rows[:8]
    pending = sum(1 for r in all_rows if r["status"] == "pending")
    incomplete = sum(1 for r in all_rows if r["status"] == "incomplete")
    last_scored = sorted(
        [r for r in all_rows if r.get("score_state") == "confirmed" and r.get("score") is not None],
        key=lambda r: r.get("ended_at") or "",
        reverse=True,
    )
    best_today = max(
        [r for r in today_rows if r.get("score_state") == "confirmed" and r.get("score") is not None],
        key=lambda r: r["score"],
        default=None,
    )
    pb_count_week = _count_pbs(conn, game, week_s.isoformat(), week_e.isoformat(), None)
    return {
        "date": today_s,
        "today": {
            "rounds": len(today_rows),
            "duration_ms": sum((r.get("duration_ms") or 0) for r in today_rows),
            "scored": sum(1 for r in today_rows if r.get("score_state") == "confirmed" and r.get("score") is not None),
            "pending": sum(1 for r in today_rows if r["status"] == "pending"),
            "best": {"value": best_today["score"], "project": best_today["project_name"], "round_id": best_today["id"], "game": best_today["game"]} if best_today else None,
        },
        "week": {
            "rounds": len(week_rows),
            "duration_ms": sum((r.get("duration_ms") or 0) for r in week_rows),
            "pbs": pb_count_week,
            "start": week_s.isoformat(),
            "end": week_e.isoformat(),
        },
        "totals": {
            "rounds": len(all_rows),
            "projects": len({r["project_id"] for r in all_rows}),
            "pending": pending,
            "incomplete": incomplete,
            "duration_ms": sum((r.get("duration_ms") or 0) for r in all_rows),
        },
        "recent": recent,
        "projects": p_agg[:10],
        "default_project_id": (last_scored[0]["project_id"] if last_scored else (p_agg[0]["project_id"] if p_agg else None)),
        "default_game": game or "all",
        "games": [
            {"game": "aimlabs", "label": "Aimlabs", "rounds": sum(1 for r in all_rows if r["game"] == "aimlabs")},
            {"game": "kovaaks", "label": "KovaaK's", "rounds": sum(1 for r in all_rows if r["game"] == "kovaaks")},
        ],
    }


def trend(conn: sqlite3.Connection, project_id: int, metric_key: str = "score", range_key: str = "all",
          today: date | None = None) -> dict:
    today = today or timeutil.now_local().date()
    project = conn.execute("SELECT p.*, p.game AS game FROM projects p WHERE p.id = ?", (project_id,)).fetchone()
    if not project:
        raise ValueError("project not found")
    rows = query_rounds(conn, project_id=project_id)
    rows_asc = sorted(rows, key=lambda r: (r.get("ended_at") or "", r["id"]))
    meta = metric_meta(metric_key)
    meta = dict(meta)
    if project["game"] == "kovaaks" and metric_key == "score":
        # KovaaK's scores are fractional (e.g. 67.919189); display them like the
        # leaderboard with two fixed decimals. Values stay full precision.
        meta["decimals"] = 2
        meta["fixed_decimals"] = 2
    points_all: list[dict] = []
    for r in rows_asc:
        m = r["metrics"].get(metric_key)
        if not m or m["state"] != "confirmed" or m["value"] is None:
            continue
        if range_key == "score" and metric_key == "score" and r.get("score_state") != "confirmed":
            continue
        points_all.append(
            {
                "round_id": r["id"],
                "date": r["local_date"],
                "ended_at": r.get("ended_at"),
                "value": float(m["value"]),
                "score": r.get("score") if r.get("score_state") == "confirmed" else None,
                "accuracy": (r["metrics"].get("accuracy") or {}).get("value") if (r["metrics"].get("accuracy") or {}).get("state") == "confirmed" else None,
                "is_best": r.get("is_best", False),
                "is_worst": r.get("is_worst", False),
                "video": bool(r.get("video_state") == "available"),
            }
        )
    # rolling averages use all preceding comparable rounds, before the visible range is applied
    for i, p in enumerate(points_all):
        window = points_all[max(0, i - 4):i + 1]
        p["rolling"] = sum(x["value"] for x in window) / len(window)
    cutoff: date | None = None
    if range_key == "30d":
        cutoff = today - timedelta(days=29)
    elif range_key == "90d":
        cutoff = today - timedelta(days=89)
    elif range_key == "1y":
        cutoff = today - timedelta(days=364)
    elif range_key == "30r":
        points_all = [p for p in points_all[-30:]]
    if cutoff:
        points_all = [p for p in points_all if date.fromisoformat(p["date"]) >= cutoff]
    best = max((p["value"] for p in points_all), default=None) if points_all else None
    # Personal best should refer to the whole history available for this project/metric.
    all_best = None
    all_values = [
        float(r["metrics"][metric_key]["value"])
        for r in rows if r["metrics"].get(metric_key, {}).get("state") == "confirmed"
        and r["metrics"][metric_key].get("value") is not None
    ]
    if all_values:
        all_best = min(all_values) if meta["direction"] == "lower" else max(all_values)
    # 每日最佳：在可见范围内按自然日聚合。分数等越高越好取最大值，耗时等越低越好取最小值；
    # 纯计数指标（direction=neutral，如射击数）没有“最佳”口径，不生成连线。
    daily_best: list[dict] = []
    direction = meta.get("direction") or "higher"
    if points_all and direction in ("higher", "lower"):
        best_by_day: dict[str, dict] = {}
        for p in points_all:
            cur = best_by_day.get(p["date"])
            if cur is None or (p["value"] > cur["value"] if direction == "higher" else p["value"] < cur["value"]):
                # 同分保留当天最早的一局，与个人最佳/极值录像的并列规则一致。
                best_by_day[p["date"]] = p
        daily_best = [
            {"date": day, "value": p["value"], "ended_at": p.get("ended_at"), "round_id": p["round_id"]}
            for day, p in sorted(best_by_day.items())
        ]
    return {
        "project": {"id": project["id"], "name": project["name"], "game": project["game"], "game_label": GAME_LABELS.get(project["game"], project["game"])},
        "metric": meta,
        "range": range_key,
        "points": points_all,
        "best": all_best,
        "daily_best": daily_best,
        "available_metrics": get_metrics_for_project(conn, project_id),
    }


def volume(conn: sqlite3.Connection, game: str | None = None, today: date | None = None, days: int = 30) -> dict:
    today = today or timeutil.now_local().date()
    start = today - timedelta(days=days - 1)
    rows = query_rounds(conn, game=game, since=start.isoformat(), until=today.isoformat())
    by_day: dict[str, dict] = {}
    for r in rows:
        d = by_day.setdefault(r["local_date"], {"date": r["local_date"], "rounds": 0, "duration_ms": 0})
        d["rounds"] += 1
        d["duration_ms"] += r.get("duration_ms") or 0
    points = []
    cur = start
    while cur <= today:
        key = cur.isoformat()
        points.append(by_day.get(key, {"date": key, "rounds": 0, "duration_ms": 0}))
        cur += timedelta(days=1)
    return {"start": start.isoformat(), "end": today.isoformat(), "points": points}


def _count_pbs(conn: sqlite3.Connection, game: str | None, start_s: str, end_s: str, project_id: int | None = None) -> int:
    prior: dict[int, float] = {}
    count = 0
    rows = conn.execute(
        """
        SELECT r.id, r.project_id, r.local_date, r.score FROM rounds r
        WHERE r.score_state = 'confirmed' AND r.score IS NOT NULL {gf} {pf}
        ORDER BY r.ended_at, r.id
        """.format(gf="AND r.game = ?" if game else "", pf="AND r.project_id = ?" if project_id else ""),
        tuple(x for x in (game, project_id) if x),
    ).fetchall()
    for r in rows:
        pid = int(r["project_id"])
        score = float(r["score"])
        if r["local_date"] >= start_s and r["local_date"] <= end_s and score > prior.get(pid, float("-inf")):
            count += 1
        prior[pid] = max(prior.get(pid, float("-inf")), score)
    return count


def summary(conn: sqlite3.Connection, period: str = "day", anchor_s: str | None = None, game: str | None = None) -> dict:
    anchor = date.fromisoformat(anchor_s) if anchor_s else timeutil.now_local().date()
    s, e, ps, pe = timeutil.period_bounds(period, anchor)
    cur_rows = query_rounds(conn, game=game, since=s.isoformat(), until=e.isoformat())
    prev_rows = query_rounds(conn, game=game, since=ps.isoformat(), until=pe.isoformat())
    cur_agg = _project_aggregate(cur_rows)
    prev_agg = {x["project_id"]: x for x in _project_aggregate(prev_rows)}
    for p in cur_agg:
        old = prev_agg.get(p["project_id"])
        p["prev_median"] = old["median"] if old else None
        p["prev_rounds"] = old["rounds"] if old else 0
        if old and p["median"] is not None and old["median"] is not None and old["median"] != 0:
            p["delta_pct"] = (p["median"] - old["median"]) / abs(old["median"]) * 100.0
        else:
            p["delta_pct"] = None
        p["delta_abs"] = (p["median"] - old["median"]) if (old and p["median"] is not None and old["median"] is not None) else None
    cur_sorted = sorted(cur_rows, key=lambda r: r.get("ended_at") or "")
    active_days = sorted({r["local_date"] for r in cur_rows})
    by_game = []
    for g, label in GAME_LABELS.items():
        grs = [r for r in cur_rows if r["game"] == g]
        if grs:
            by_game.append({"game": g, "label": label, "rounds": len(grs), "duration_ms": sum((r.get("duration_ms") or 0) for r in grs)})
    pb_rows = _pbs_in_period(conn, game, s.isoformat(), e.isoformat())
    best_round = None
    # Overall "best" is not comparable across projects; expose largest score only as a card with project context.
    scored = [r for r in cur_rows if r.get("score_state") == "confirmed" and r.get("score") is not None]
    if scored:
        b = max(scored, key=lambda r: r["score"])
        best_round = {"value": b["score"], "project": b["project_name"], "round_id": b["id"], "date": b["local_date"], "game": b["game"]}
    prev_total = len(prev_rows)
    return {
        "period": period,
        "period_label": PERIOD_LABELS.get(period, period),
        "anchor": anchor.isoformat(),
        "start": s.isoformat(),
        "end": e.isoformat(),
        "prev_start": ps.isoformat(),
        "prev_end": pe.isoformat(),
        "current": {
            "rounds": len(cur_rows),
            "duration_ms": sum((r.get("duration_ms") or 0) for r in cur_rows),
            "active_days": len(active_days),
            "scored": sum(1 for r in cur_rows if r.get("score_state") == "confirmed" and r.get("score") is not None),
            "pending": sum(1 for r in cur_rows if r["status"] == "pending"),
            "incomplete": sum(1 for r in cur_rows if r["status"] == "incomplete"),
            "new_pbs": len(pb_rows),
            "prev_rounds": prev_total,
            "rounds_delta": len(cur_rows) - prev_total,
            "by_game": by_game,
            "best": best_round,
        },
        "projects": sorted(cur_agg, key=lambda x: (-x["rounds"], -(x["best"] or 0))),
        "pbs": pb_rows,
        "rounds": cur_sorted,
    }


def _pbs_in_period(conn: sqlite3.Connection, game: str | None, start_s: str, end_s: str) -> list[dict]:
    # 与录像保留的“历史最高分突破”共用同一公共实现，保证 PB / 突破名单逐项一致。
    # 保留名单（record_breakthroughs）按 (ended_at, id) 升序；总结页“新纪录”列表按
    # 最新突破在前展示，因此这里按同一口径倒序返回（同一时间后插入的 id 在前）。
    # 只改返回顺序，不改是否命中、数量或保留/清理规则。
    from . import 周期 as cycle

    rows = [
        x for x in cycle.record_breakthroughs(conn, game=game)
        if start_s <= x["local_date"] <= end_s
    ]
    rows.sort(key=lambda x: (x["ended_at"] or "", x["round_id"]), reverse=True)
    return [
        {
            "round_id": x["round_id"], "project_id": x["project_id"],
            "project_name": x["project_name"], "game": x["game"],
            "score": x["score"], "date": x["local_date"],
        }
        for x in rows
    ]


def calendar(conn: sqlite3.Connection, game: str | None = None, today: date | None = None, days: int = 365) -> dict:
    today = today or timeutil.now_local().date()
    start = today - timedelta(days=days - 1)
    rows = query_rounds(conn, game=game, since=start.isoformat(), until=today.isoformat())
    by_day: dict[str, dict] = {}
    for r in rows:
        d = by_day.setdefault(r["local_date"], {"date": r["local_date"], "rounds": 0, "duration_ms": 0})
        d["rounds"] += 1
        d["duration_ms"] += r.get("duration_ms") or 0
    days_out = []
    cur = start
    while cur <= today:
        key = cur.isoformat()
        days_out.append(by_day.get(key, {"date": key, "rounds": 0, "duration_ms": 0}))
        cur += timedelta(days=1)
    # streak ending today (or yesterday if today has no round yet)
    active = {d["date"] for d in days_out if d["rounds"] > 0}
    streak = 0
    cur = today if today.isoformat() in active else today - timedelta(days=1)
    while cur.isoformat() in active:
        streak += 1
        cur -= timedelta(days=1)
    best_streak = 0
    run = 0
    prev = None
    for d in days_out:
        if d["rounds"] > 0:
            run = run + 1 if prev and (date.fromisoformat(d["date"]) - date.fromisoformat(prev)).days == 1 else 1
            best_streak = max(best_streak, run)
            prev = d["date"]
        else:
            run = 0
            prev = None
    return {"start": start.isoformat(), "end": today.isoformat(), "days": days_out, "streak": streak, "best_streak": best_streak}


def sessions(conn: sqlite3.Connection, game: str | None = None, idle_minutes: int = 30, limit: int = 30) -> list[dict]:
    rows = query_rounds(conn, game=game)
    asc = sorted(rows, key=lambda r: (r.get("ended_at") or "", r["id"]))
    groups: list[list[dict]] = []
    cur: list[dict] = []
    prev_end: datetime | None = None
    for r in asc:
        end = timeutil.parse_iso(r.get("ended_at"))
        if cur and end and prev_end and (end - prev_end).total_seconds() > idle_minutes * 60:
            groups.append(cur)
            cur = []
        cur.append(r)
        prev_end = end or prev_end
    if cur:
        groups.append(cur)
    out = []
    for g in groups:
        start = min((timeutil.parse_iso(r.get("started_at")) or timeutil.parse_iso(r.get("ended_at"))) for r in g) if g else None
        end = max((timeutil.parse_iso(r.get("ended_at")) or timeutil.parse_iso(r.get("started_at"))) for r in g) if g else None
        p_names = []
        for r in sorted(g, key=lambda x: x.get("ended_at") or ""):
            if r["project_name"] not in p_names:
                p_names.append(r["project_name"])
        best_round = max(
            (r for r in g if r.get("score_state") == "confirmed" and r.get("score") is not None),
            key=lambda r: r["score"],
            default=None,
        )
        out.append(
            {
                "start": timeutil.iso_local(start) if start else None,
                "end": timeutil.iso_local(end) if end else None,
                "rounds": len(g),
                "duration_ms": sum((r.get("duration_ms") or 0) for r in g),
                "projects": p_names,
                "project_count": len({r["project_id"] for r in g}),
                "games": sorted({r["game_label"] for r in g}),
                "best": best_round["score"] if best_round else None,
                "best_game": best_round["game"] if best_round else None,
                "round_ids": [r["id"] for r in g],
            }
        )
    return list(reversed(out[-limit:]))


def _goal_confirmed_values(rounds: list[dict], key: str) -> list[float]:
    """取已确认指标值；待确认/缺分数不入目标统计，0 分仍有效。"""
    vals: list[float] = []
    for rr in rounds:
        m = rr.get("metrics", {}).get(key)
        if m and m.get("state") == "confirmed" and m.get("value") is not None:
            vals.append(float(m["value"]))
    return vals


def goals_with_progress(conn: sqlite3.Connection, today: date | None = None, game: str | None = None) -> list[dict]:
    today = today or timeutil.now_local().date()
    week_s, week_e = timeutil.week_bounds(today)
    rows = conn.execute(
        "SELECT g.*, p.name AS project_name, p.game AS game FROM goals g LEFT JOIN projects p ON p.id = g.project_id WHERE g.active = 1 ORDER BY g.id DESC"
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        # 目标跟随页面当前的游戏筛选：项目目标只在所属游戏查看；全部项目目标按该游戏统计。
        if game and d.get("project_id") and d.get("game") != game:
            continue
        kind = d["kind"]
        period = GOAL_PERIOD.get(kind) or d.get("period") or "week"
        is_day = period == "day"
        d["period"] = period
        d["kind_label"] = GOAL_DEFAULT_TITLES.get(kind, kind)
        d["period_label"] = "今日" if is_day else "本周"
        d["period_start"] = (today if is_day else week_s).isoformat()
        d["period_end"] = (today if is_day else week_e).isoformat()
        d["direction"] = "higher"
        row_metric_key = d.get("metric_key") or "score"
        d["metric_key"] = "score"
        d["metric_label"] = metric_meta("score")["label"]
        d["sample"] = None
        d["scope"] = "period"
        current: float | None = None
        start = d["period_start"]
        end = d["period_end"]

        if kind in ("weekly_count", "daily_count"):
            cur = query_rounds(conn, game=game, project_id=d["project_id"], since=start, until=end)
            current = float(len(cur))
            d["unit"] = "局"
            d["sample"] = len(cur)
        elif kind in ("weekly_minutes", "daily_minutes"):
            cur = query_rounds(conn, game=game, project_id=d["project_id"], since=start, until=end)
            current = round(sum((x.get("duration_ms") or 0) for x in cur) / 60000.0, 1)
            d["unit"] = "分钟"
            d["sample"] = len(cur)
        elif kind in ("project_score", "weekly_avg_score", "daily_score", "daily_avg_score",
                      "project_metric", "daily_metric", "daily_accuracy", "daily_avg_accuracy"):
            # 旧 project_* 目标是“历史最高/最佳分”（不按周截断）；新平均分和日目标按周期统计。
            legacy_all_time = kind in ("project_score", "project_metric")
            if kind in ("project_score", "daily_score"):
                key = "score"
            elif kind in ("weekly_avg_score", "daily_avg_score"):
                key = "score"
            elif kind in ("daily_accuracy", "daily_avg_accuracy"):
                # 目标里的“命中率”就是记录页的准确率（accuracy = 命中数 / 发射数，0–100）。
                key = "accuracy"
            else:
                key = row_metric_key
            meta = metric_meta(key)
            d["metric_key"] = key
            d["metric_label"] = meta["label"]
            d["direction"] = meta["direction"]
            d["unit"] = meta["unit"]
            d["scope"] = "all" if legacy_all_time else "period"
            rounds = query_rounds(conn, game=game, project_id=d["project_id"])
            if not legacy_all_time:
                rounds = [rr for rr in rounds if start <= (rr.get("local_date") or "") <= end]
            vals = _goal_confirmed_values(rounds, key)
            d["sample"] = len(vals)
            if vals:
                if kind in ("weekly_avg_score", "daily_avg_score", "daily_avg_accuracy"):
                    current = sum(vals) / len(vals)
                    d["direction"] = "higher"
                elif meta["direction"] == "lower":
                    current = min(vals)
                else:
                    current = max(vals)

        d["current"] = current
        target = float(d["target"]) if d["target"] is not None else None
        d["target"] = target
        if current is not None and target:
            if d["direction"] == "lower":
                d["done"] = current <= target
                d["progress"] = 100.0 if current <= 0 else max(0.0, min(100.0, target / current * 100.0))
            else:
                d["done"] = current >= target
                d["progress"] = max(0.0, min(100.0, current / target * 100.0))
        else:
            d["progress"] = 0.0
            d["done"] = False
        out.append(d)
    return out


def plans_with_progress(conn: sqlite3.Connection, today: date | None = None) -> list[dict]:
    today = today or timeutil.now_local().date()
    week_s, week_e = timeutil.week_bounds(today)
    plans = conn.execute("SELECT * FROM plans WHERE active = 1 ORDER BY id DESC").fetchall()
    out = []
    for p in plans:
        d = dict(p)
        items = conn.execute(
            """
            SELECT pi.id, pi.project_id, pi.target_rounds, pj.name AS project_name, pj.game AS game
            FROM plan_items pi JOIN projects pj ON pj.id = pi.project_id
            WHERE pi.plan_id = ? ORDER BY pi.id
            """,
            (p["id"],),
        ).fetchall()
        item_out = []
        for it in items:
            cur = query_rounds(conn, project_id=it["project_id"], since=week_s.isoformat(), until=week_e.isoformat())
            done = min(len(cur), int(it["target_rounds"]))
            item_out.append({**dict(it), "done": done, "rounds": len(cur), "progress": min(100.0, done / int(it["target_rounds"]) * 100.0) if it["target_rounds"] else 0})
        d["items"] = item_out
        d["progress"] = (sum(i["progress"] for i in item_out) / len(item_out)) if item_out else 0.0
        out.append(d)
    return out
