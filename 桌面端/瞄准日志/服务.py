from __future__ import annotations

import csv
import io
import json
import math
import mimetypes
import os
import re
import sqlite3
import subprocess
import threading
import time
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from . import 分析 as analytics, 录制 as capture, 数据库 as db, 数据迁移 as datamove, 导入 as importer, 文字识别 as ocr, 路径 as paths, 录像保留 as retention, 时间工具 as timeutil, AI复盘 as ai, 对比复盘 as group_ai, 局内表现 as performance, 训练法 as guides, 动作分析 as action, 教练对照 as coach, 自动复盘 as auto_review

APP_VERSION = "0.6.13"
DEFAULT_PORT = 52731
_quit_callback: Callable[[], None] | None = None
_server_ref: "AimLogHTTPServer | None" = None


def set_quit_callback(cb: Callable[[], None]) -> None:
    global _quit_callback
    _quit_callback = cb


def _json_safe(value: Any) -> Any:
    if isinstance(value, sqlite3.Row):
        return {k: _json_safe(value[k]) for k in value.keys()}
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _as_int(q: dict, key: str, default: int | None = None) -> int | None:
    raw = q.get(key)
    if raw in (None, ""):
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _game(q: dict) -> str | None:
    g = q.get("game")
    return g if g in ("aimlabs", "kovaaks") else None


def _error(message: str, status: int = 400) -> tuple[int, dict]:
    return status, {"ok": False, "error": message}


def api_bootstrap(conn: sqlite3.Connection, body: dict | None = None) -> tuple[int, dict]:
    settings = {
        k: db.get_setting(conn, k, db.DEFAULT_SETTINGS.get(k))
        for k in ("retention_mode", "retention_confirmed", "retention_grace_hours", "retention_recent_days",
                  "retention_keep_day", "retention_keep_week", "retention_keep_month",
                  "retention_keep_breakthroughs", "retention_keep_daily_best",
                  "capture_enabled", "capture_audio_enabled", "capture_audio_source", "auto_import_enabled", "autostart_enabled", "scan_interval_seconds",
                  "aimlabs_replays_dir", "kovaaks_stats_dir", "theme")
    }
    return 200, {
        "ok": True,
        "version": APP_VERSION,
        "data_dir": str(paths.get_data_dir()),
        "db_path": str(paths.db_path()),
        "settings": settings,
        "needs_retention_choice": not db.get_setting_bool(conn, "retention_confirmed", False),
        "retention_mode": db.get_setting(conn, "retention_mode", "extremes"),
        "projects": analytics.list_projects(conn),
        "games": [
            {"key": "aimlabs", "name": "Aimlabs"},
            {"key": "kovaaks", "name": "KovaaK's"},
        ],
        "capture": capture.get_manager().state() if capture._manager else {"recording": False, "active": None},
    }


def api_overview(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    return 200, {"ok": True, **analytics.overview(conn, _game(q))}


def api_projects(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    return 200, {"ok": True, "projects": analytics.list_projects(conn, _game(q))}


def api_trend(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    pid = _as_int(q, "project_id")
    if not pid:
        return _error("缺少 project_id")
    metric = q.get("metric") or "score"
    rng = q.get("range") or "all"
    try:
        return 200, {"ok": True, **analytics.trend(conn, pid, metric, rng)}
    except ValueError as exc:
        return _error(str(exc), 404)


def api_volume(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    days = min(730, max(7, _as_int(q, "days", 30) or 30))
    return 200, {"ok": True, **analytics.volume(conn, _game(q), days=days)}


def api_rounds(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    project_id = _as_int(q, "project_id")
    status = q.get("status") if q.get("status") in ("complete", "pending", "incomplete") else None
    limit = min(500, max(1, _as_int(q, "limit", 100) or 100))
    only_favorite = str(q.get("favorite") or "") in ("1", "true", "yes")
    rounds = analytics.query_rounds(
        conn, game=_game(q), project_id=project_id, status=status, tag=q.get("tag") or None,
        limit=None if only_favorite else limit,
    )
    if only_favorite:
        rounds = [r for r in rounds if r.get("pinned")][:limit]
    needle = (q.get("q") or "").strip().casefold()
    if needle:
        rounds = [r for r in rounds if needle in r["project_name"].casefold() or needle in (r.get("notes") or "").casefold()]
    return 200, {
        "ok": True,
        "rounds": rounds,
        "total": len(rounds),
        "status_counts": {
            "all": conn.execute("SELECT COUNT(*) n FROM rounds").fetchone()["n"],
            "pending": conn.execute("SELECT COUNT(*) n FROM rounds WHERE status='pending'").fetchone()["n"],
            "incomplete": conn.execute("SELECT COUNT(*) n FROM rounds WHERE status='incomplete'").fetchone()["n"],
        },
    }


def api_round_detail(conn: sqlite3.Connection, rid: int) -> tuple[int, dict]:
    r = analytics.get_round(conn, rid)
    if not r:
        return _error("对局不存在", 404)
    return 200, {"ok": True, "round": r}


def api_round_performance(conn: sqlite3.Connection, rid: int) -> tuple[int, dict]:
    data = performance.get_round_performance(conn, rid)
    if data is None:
        return _error("对局不存在", 404)
    return 200, {"ok": True, **data}


def api_round_motion(conn: sqlite3.Connection, rid: int) -> tuple[int, dict]:
    if conn.execute("SELECT 1 FROM rounds WHERE id = ?", (rid,)).fetchone() is None:
        return _error("对局不存在", 404)
    return 200, {"ok": True, "round_id": rid, **action.round_motion(conn, rid)}


def api_round_update(conn: sqlite3.Connection, rid: int, body: dict) -> tuple[int, dict]:
    r = conn.execute("SELECT * FROM rounds WHERE id = ?", (rid,)).fetchone()
    if not r:
        return _error("对局不存在", 404)
    if "notes" in body:
        new = str(body.get("notes") or "")[:4000]
        db.log_change(conn, rid, "notes", r["notes"], new, "user")
        conn.execute("UPDATE rounds SET notes = ?, updated_at = ? WHERE id = ?", (new, timeutil.utc_now_iso(), rid))
    if "tags" in body:
        raw = body.get("tags") or []
        if isinstance(raw, str):
            raw = [x.strip() for x in re.split(r"[,，]", raw) if x.strip()]
        tags = list(dict.fromkeys(str(x).strip()[:24] for x in raw if str(x).strip()))[:12]
        db.log_change(conn, rid, "tags", r["tags"], json.dumps(tags, ensure_ascii=False), "user")
        conn.execute("UPDATE rounds SET tags = ?, updated_at = ? WHERE id = ?", (json.dumps(tags, ensure_ascii=False), timeutil.utc_now_iso(), rid))
    if "pinned" in body or "favorite" in body:
        pin = 1 if body.get("favorite", body.get("pinned")) else 0
        db.log_change(conn, rid, "pinned", r["pinned"], pin, "user")
        conn.execute("UPDATE rounds SET pinned = ?, updated_at = ? WHERE id = ?", (pin, timeutil.utc_now_iso(), rid))
    conn.commit()
    retention.apply(conn)
    return api_round_detail(conn, rid)


def api_round_favorite(conn: sqlite3.Connection, rid: int, body: dict) -> tuple[int, dict]:
    r = conn.execute("SELECT id, pinned FROM rounds WHERE id = ?", (rid,)).fetchone()
    if not r:
        return _error("对局不存在", 404)
    value = bool(body.get("value", body.get("favorite", True)))
    pin = 1 if value else 0
    if int(r["pinned"]) != pin:
        db.log_change(conn, rid, "pinned", r["pinned"], pin, "user")
        conn.execute("UPDATE rounds SET pinned = ?, updated_at = ? WHERE id = ?", (pin, timeutil.utc_now_iso(), rid))
        conn.commit()
        retention.apply(conn)
    data = analytics.get_round(conn, rid)
    return 200, {"ok": True, "round": data}


def api_round_metric(conn: sqlite3.Connection, rid: int, body: dict) -> tuple[int, dict]:
    r = conn.execute("SELECT * FROM rounds WHERE id = ?", (rid,)).fetchone()
    if not r:
        return _error("对局不存在", 404)
    key = str(body.get("key") or "").strip()
    if not key or len(key) > 60:
        return _error("字段名无效")
    raw = body.get("value")
    if raw in (None, ""):
        return _error("请输入数字")
    try:
        value = float(str(raw).replace(",", "").replace("%", "").strip())
    except ValueError:
        return _error("请输入有效数字")
    existing = conn.execute("SELECT * FROM metrics WHERE round_id = ? AND key = ?", (rid, key)).fetchone()
    meta = importer.make_metric(key, value, source="user")
    old = existing["value"] if existing else None
    now = timeutil.utc_now_iso()
    if existing:
        conn.execute(
            """
            UPDATE metrics SET value=?, value_text=?, source='user', confidence=1.0, state='confirmed', updated_at=?
            WHERE round_id=? AND key=?
            """,
            (value, str(value), now, rid, key),
        )
    else:
        conn.execute(
            """
            INSERT INTO metrics(round_id, key, label, value, value_text, unit, direction, decimals, primary_metric,
                                source, raw_text, confidence, state, updated_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 'user', ?, 1.0, 'confirmed', ?)
            """,
            (rid, key, meta["label"], value, str(value), meta["unit"], meta["direction"], meta["decimals"], meta["primary"], str(value), now),
        )
    if key == "score":
        conn.execute("UPDATE rounds SET score = ?, score_state = 'confirmed', updated_at = ? WHERE id = ?", (value, now, rid))
    db.log_change(conn, rid, key, old, value, "user")
    db.recompute_status(conn, rid)
    conn.commit()
    retention.apply(conn)
    return api_round_detail(conn, rid)


def api_round_confirm_pending(conn: sqlite3.Connection, rid: int) -> tuple[int, dict]:
    r = conn.execute("SELECT * FROM rounds WHERE id = ?", (rid,)).fetchone()
    if not r:
        return _error("对局不存在", 404)
    rows = conn.execute("SELECT * FROM metrics WHERE round_id = ? AND state = 'pending' AND value IS NOT NULL", (rid,)).fetchall()
    now = timeutil.utc_now_iso()
    for m in rows:
        conn.execute("UPDATE metrics SET state = 'confirmed', confidence = COALESCE(confidence, 0.9), updated_at = ? WHERE round_id = ? AND key = ?", (now, rid, m["key"]))
        db.log_change(conn, rid, m["key"], f"待确认:{m['value']}", m["value"], "user")
        if m["key"] == "score":
            conn.execute("UPDATE rounds SET score = ?, score_state = 'confirmed', updated_at = ? WHERE id = ?", (m["value"], now, rid))
    db.recompute_status(conn, rid)
    conn.commit()
    retention.apply(conn)
    return api_round_detail(conn, rid)


def api_round_delete(conn: sqlite3.Connection, rid: int, body: dict) -> tuple[int, dict]:
    r = conn.execute("SELECT * FROM rounds WHERE id = ?", (rid,)).fetchone()
    if not r:
        return _error("对局不存在", 404)
    media = []
    if body.get("delete_video", True) and r["video_path"]:
        media.append(r["video_path"])
    if body.get("delete_screenshot", True) and r["screenshot_path"]:
        media.append(r["screenshot_path"])
    conn.execute("DELETE FROM rounds WHERE id = ?", (rid,))
    conn.commit()
    for rel in media:
        try:
            p = paths.get_data_dir() / rel
            if p.is_file() and p.is_relative_to(paths.get_data_dir()):
                p.unlink()
        except OSError:
            pass
    retention.apply(conn)
    return 200, {"ok": True, "deleted": rid}


def api_scan(conn: sqlite3.Connection, body: dict | None = None) -> tuple[int, dict]:
    result = importer.scan_and_import(conn, force=bool((body or {}).get("force")))
    retention.apply(conn)
    return 200, {"ok": True, **result}


def api_summary(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    period = q.get("period") if q.get("period") in ("day", "week", "month", "year") else "week"
    anchor = q.get("anchor") or None
    try:
        data = analytics.summary(conn, period, anchor, _game(q))
    except ValueError as exc:
        return _error(str(exc))
    return 200, {"ok": True, **data}


def api_calendar(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    return 200, {"ok": True, **analytics.calendar(conn, _game(q))}


def api_sessions(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    return 200, {"ok": True, "sessions": analytics.sessions(conn, _game(q))}


def _goals_payload(conn: sqlite3.Connection, q: dict | None = None) -> dict:
    q = q or {}
    today = timeutil.now_local().date()
    week_s, week_e = timeutil.week_bounds(today)
    return {
        "ok": True,
        "goals": analytics.goals_with_progress(conn, today=today, game=_game(q)),
        "today": today.isoformat(),
        "week_start": week_s.isoformat(),
        "week_end": week_e.isoformat(),
    }


def api_goals(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    return 200, _goals_payload(conn, q)


def api_goal_create(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    kind = body.get("kind")
    if kind not in analytics.GOAL_KINDS:
        return _error("未知目标类型")
    try:
        target = float(body.get("target"))
    except (TypeError, ValueError):
        return _error("目标值无效")
    if not math.isfinite(target) or target <= 0:
        return _error("目标必须大于 0")
    if kind in ("daily_accuracy", "daily_avg_accuracy") and target > 100:
        return _error("命中率目标不能超过 100")
    project_id = None
    if kind in analytics.GOAL_PROJECT_KINDS:
        raw_project = body.get("project_id")
        if not raw_project:
            return _error("请选择项目")
        try:
            project_id = int(raw_project)
        except (TypeError, ValueError):
            return _error("项目无效")
        if not conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
            return _error("项目不存在")
    title = str(body.get("title") or "").strip()[:80]
    if not title:
        title = analytics.GOAL_DEFAULT_TITLES[kind]
    metric_key = "score"
    if kind in ("project_metric", "daily_metric"):
        raw_metric = body.get("metric_key", "score")
        if not isinstance(raw_metric, str) or raw_metric not in importer.METRIC_DEFS:
            return _error("未知指标")
        if importer.METRIC_DEFS[raw_metric].get("direction") == "neutral":
            return _error("该指标不支持目标")
        metric_key = raw_metric
    elif kind in ("daily_accuracy", "daily_avg_accuracy"):
        # 两类命中率目标固定取准确率指标；落库也写 accuracy，避免直接查库/备份被误读成 score。
        metric_key = "accuracy"
    period = analytics.GOAL_PERIOD[kind]
    dup = conn.execute(
        """SELECT 1 FROM goals WHERE active = 1 AND kind = ? AND COALESCE(project_id, 0) = ?
           AND COALESCE(NULLIF(metric_key, ''), 'score') = ? AND period = ? AND ABS(target - ?) < 1e-9""",
        (kind, project_id or 0, metric_key, period, target),
    ).fetchone()
    if dup:
        return _error("已存在相同的目标")
    conn.execute(
        "INSERT INTO goals(kind, title, target, project_id, metric_key, period, active, created_at) VALUES(?, ?, ?, ?, ?, ?, 1, ?)",
        (kind, title, target, project_id, metric_key, period, timeutil.now_local().isoformat(timespec="seconds")),
    )
    conn.commit()
    return 200, _goals_payload(conn)


def api_goal_delete(conn: sqlite3.Connection, gid: int) -> tuple[int, dict]:
    conn.execute("DELETE FROM goals WHERE id = ?", (gid,))
    conn.commit()
    return 200, _goals_payload(conn)


def api_plans(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    return 200, {"ok": True, "plans": analytics.plans_with_progress(conn)}


def api_plan_create(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    title = str(body.get("title") or "").strip()[:80]
    if not title:
        return _error("请填写计划名称")
    items = body.get("items") or []
    valid = []
    for it in items:
        try:
            pid = int(it.get("project_id"))
            n = max(1, int(it.get("target_rounds") or 1))
        except (TypeError, ValueError, AttributeError):
            continue
        if pid:
            valid.append((pid, min(n, 100)))
    if not valid:
        return _error("至少添加一个项目")
    ws = timeutil.week_bounds(timeutil.now_local().date())[0].isoformat()
    cur = conn.execute(
        "INSERT INTO plans(title, description, week_start, active, created_at) VALUES(?, ?, ?, 1, ?)",
        (title, str(body.get("description") or "")[:400], ws, timeutil.utc_now_iso()),
    )
    plan_id = int(cur.lastrowid)
    seen = set()
    for pid, n in valid:
        if pid in seen:
            continue
        seen.add(pid)
        conn.execute("INSERT OR IGNORE INTO plan_items(plan_id, project_id, target_rounds) VALUES(?, ?, ?)", (plan_id, pid, n))
    conn.commit()
    return 200, {"ok": True, "plans": analytics.plans_with_progress(conn)}


def api_plan_delete(conn: sqlite3.Connection, pid: int) -> tuple[int, dict]:
    conn.execute("DELETE FROM plans WHERE id = ?", (pid,))
    conn.commit()
    return 200, {"ok": True, "plans": analytics.plans_with_progress(conn)}


def api_training_guides(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    items, problems = guides.discover_guides()
    summaries = []
    for g in items:
        item = guides.guide_summary(g)
        breakdown, _err = guides.load_breakdown(g)
        item["video_breakdown"] = guides.breakdown_summary(breakdown) if breakdown else None
        summaries.append(item)
    return 200, {
        "ok": True,
        "guides": summaries,
        "problems": problems,
        # 训练主页的任务投影（只读）：每日处方的今日进度 + 每周清单的本周进度。
        "home": [guides.home_tasks(conn, g) for g in items],
    }


def api_training_guide_detail(conn: sqlite3.Connection, guide_id: str) -> tuple[int, dict]:
    guide = guides.find_guide(guide_id)
    if guide is None:
        return _error("训练法包不存在或未能加载", 404)
    today = timeutil.now_local().date().isoformat()
    breakdown, breakdown_error = guides.load_breakdown(guide)
    return 200, {
        "ok": True,
        "guide": guide,
        "today": today,
        "tasks": guides.matched_tasks(conn, guide, today),
        "round_options": guides.eligible_rounds(conn, guide),
        "reflections": guides.list_reflections(conn, guide_id),
        "video_breakdown": guides.public_breakdown(guide, breakdown, conn) if breakdown else None,
        "video_breakdown_error": breakdown_error,
    }


def api_training_reflection_save(conn: sqlite3.Connection, guide_id: str, reflection_id: int | None, body: dict) -> tuple[int, dict]:
    guide = guides.find_guide(guide_id)
    if guide is None:
        return _error("训练法包不存在或未能加载", 404)
    if not isinstance(body, dict):
        body = {}
    try:
        saved_id = guides.save_reflection(conn, guide, body, reflection_id)
    except ValueError as exc:
        return _error(str(exc))
    return 200, {
        "ok": True,
        "id": saved_id,
        "reflections": guides.list_reflections(conn, guide_id),
    }


def api_training_reflection_delete(conn: sqlite3.Connection, guide_id: str, reflection_id: int) -> tuple[int, dict]:
    if guides.find_guide(guide_id) is None:
        return _error("训练法包不存在或未能加载", 404)
    if not guides.delete_reflection(conn, guide_id, reflection_id):
        return _error("这条复盘记录不存在", 404)
    return 200, {"ok": True, "reflections": guides.list_reflections(conn, guide_id)}


def api_retention(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    p = retention.classify(conn)
    return 200, {"ok": True, **p, "preview": retention.preview(conn, p["mode"]), "periodic": retention.periodic_summary(conn)}


def _parse_period_list(raw: Any) -> list[str]:
    """严格校验 JSON 里的 periods：必须是 list，元素只能是 day/week/month。"""
    if not isinstance(raw, list):
        raise ValueError("periods 应为列表")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or item not in retention.KEEP_FLAGS:
            raise ValueError("periods 含无效周期类型")
        if item not in out:
            out.append(item)
    return out


def _parse_retention_option_body(body: Any, *, require_any: bool = False) -> dict[str, Any]:
    """校验额外保留选项（periods / breakthroughs / daily_best），不写任何设置。

    只有在键出现时才更新：省略表示沿用已保存值；显式传错类型（含 null、1/0、
    "true"）一律判为非法，由调用方返回 400 并保持原设置不变。
    """
    if not isinstance(body, dict):
        raise ValueError("请求体应为 JSON 对象")
    out: dict[str, Any] = {}
    if "periods" in body:
        out["periods"] = _parse_period_list(body["periods"])
    for key in ("breakthroughs", "daily_best"):
        if key in body:
            value = body[key]
            if not isinstance(value, bool):
                raise ValueError(f"{key} 应为布尔值")
            out[key] = value
    if require_any and not out:
        raise ValueError("至少需要 periods、breakthroughs、daily_best 之一")
    return out


def _parse_preview_flag(raw: Any, name: str) -> bool | None:
    """预览参数：查询串用 1/0，POST 也接受布尔值；省略（None）表示沿用已保存值。

    查询串里显式出现但为空（如 ``breakthroughs=``）按“本次关闭”处理，不回退到已保存值；
    这与 ``periods=`` 空串表示“无周期”保持同一语义：只有省略才使用已保存值。
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        text = raw.strip().lower()
        if not text:
            return False
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    raise ValueError(f"{name} 应为 1 或 0")


def _parse_preview_periods(raw: Any) -> list[str] | None:
    """预览参数：periods=day,week；空串/空列表表示本次不启用任何周期极值，None 表示沿用已保存值。"""
    if raw is None:
        return None
    if isinstance(raw, str):
        if not raw.strip():
            return []
        tokens = [x.strip() for x in raw.split(",") if x.strip()]
    elif isinstance(raw, list):
        tokens = []
        for item in raw:
            if not isinstance(item, str):
                raise ValueError("periods 应为逗号分隔的周期名")
            tokens.extend(x.strip() for x in item.split(",") if x.strip())
    else:
        raise ValueError("periods 应为逗号分隔的周期名")
    out: list[str] = []
    for token in tokens:
        if token not in retention.KEEP_FLAGS:
            raise ValueError("periods 含无效周期类型")
        if token not in out:
            out.append(token)
    return out


def api_retention_preview(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    mode = q.get("mode") or "extremes"
    try:
        # 草稿预览：传入的选项只用于本次计算，不写设置；省略的参数沿用已保存值。
        keep_periods = _parse_preview_periods(q.get("periods")) if "periods" in q else None
        keep_breakthroughs = _parse_preview_flag(q.get("breakthroughs"), "breakthroughs") if "breakthroughs" in q else None
        keep_daily_best = _parse_preview_flag(q.get("daily_best"), "daily_best") if "daily_best" in q else None
        p = retention.preview(
            conn, mode, keep_period_types=keep_periods,
            keep_breakthroughs=keep_breakthroughs, keep_daily_best=keep_daily_best,
        )
    except ValueError as exc:
        return _error(str(exc))
    return 200, {"ok": True, **p}


def api_retention_choose(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    if not isinstance(body, dict):
        return _error("请求体应为 JSON 对象")
    mode = body.get("mode") or "extremes"
    audio_source = body.get("audio_source")
    if audio_source is not None and audio_source not in ("game", "desktop"):
        return _error("unknown audio source")
    if mode not in retention.VALID_MODES:
        return _error("unknown retention mode")
    try:
        options = _parse_retention_option_body(body)
    except ValueError as exc:
        return _error(str(exc))
    # 全部校验通过后才交给 choose_policy：mode/audio_source/选项与 apply 在同一事务里
    # 提交，只 apply 一次、只 commit 一次，不会先按主模式删了本应被新选项保护的录像。
    try:
        result = retention.choose_policy(
            conn, mode,
            periods=options.get("periods"),
            breakthroughs=options.get("breakthroughs"),
            daily_best=options.get("daily_best"),
            audio_source=audio_source,
        )
    except ValueError as exc:
        return _error(str(exc))
    return 200, {"ok": True, **result}


def api_retention_options(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    """保存额外长期保留选项并只重算一次；至少提供一个字段，类型非法返回 400。"""
    try:
        options = _parse_retention_option_body(body, require_any=True)
    except ValueError as exc:
        return _error(str(exc))
    try:
        result = retention.set_keep_options(
            conn,
            period_types=options.get("periods"),
            breakthroughs=options.get("breakthroughs"),
            daily_best=options.get("daily_best"),
        )
    except ValueError as exc:
        return _error(str(exc))
    return 200, {"ok": True, **result}


def api_retention_periodic(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    raw = body.get("periods")
    if raw is None:
        raw = [pt for pt in ("day", "week", "month") if body.get("keep_" + pt)]
    if not isinstance(raw, list):
        return _error("periods 应为列表")
    try:
        result = retention.set_keep_periods(conn, raw)
        return 200, result
    except Exception as exc:
        return _error(str(exc), 400)


def api_settings(conn: sqlite3.Connection, body: dict | None = None) -> tuple[int, dict]:
    if body and body.get("action") == "update":
        allowed_num = {"retention_grace_hours", "retention_recent_days", "scan_interval_seconds"}
        allowed_bool = {"capture_enabled", "capture_audio_enabled", "auto_import_enabled", "autostart_enabled"}
        allowed_str = {"aimlabs_replays_dir", "kovaaks_stats_dir", "theme", "capture_audio_source"}
        for k, v in (body.get("values") or {}).items():
            if k in allowed_num:
                try:
                    f = float(v)
                except (TypeError, ValueError):
                    continue
                if k == "retention_grace_hours":
                    f = min(24 * 365, max(1, f))
                elif k == "retention_recent_days":
                    f = min(3650, max(1, f))
                elif k == "scan_interval_seconds":
                    f = min(300, max(2, f))
                db.set_setting(conn, k, int(f) if f.is_integer() else f)
            elif k in allowed_bool:
                db.set_setting(conn, k, "1" if v else "0")
                if k == "autostart_enabled":
                    try:
                        from . import 开机自启 as autostart
                        autostart.set_enabled(bool(v))
                    except Exception:
                        pass
            elif k in allowed_str:
                if k == "capture_audio_source" and v not in ("game", "desktop"):
                    continue
                db.set_setting(conn, k, str(v or "")[:1000])
        conn.commit()
        if body and body.get("action") == "update" and "theme" in (body.get("values") or {}):
            try:
                from . import 桌面 as desktop
                # Edge 自绘标题栏跟随 ui-profile 的 browser.theme；等本次响应返回后关闭并
                # 重建 AimLog 的 Edge 窗口，让标题栏与页面同时切换（后台线程，不阻塞请求）。
                threading.Thread(
                    target=desktop.on_theme_changed,
                    args=(db.get_setting(conn, "theme", "dark"),),
                    name="aimlog-theme-restart", daemon=True,
                ).start()
            except Exception:
                pass
        if capture._manager:
            capture._manager.wake()
    return 200, {"ok": True, "settings": {k: db.get_setting(conn, k) for k in db.DEFAULT_SETTINGS}}


def _ai_error(exc: "ai.AIError") -> tuple[int, dict]:
    return exc.status, {"ok": False, "error": exc.message}


def api_ai_config(conn: sqlite3.Connection) -> tuple[int, dict]:
    return 200, {"ok": True, **ai.get_config(conn)}


def api_ai_key(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    try:
        return 200, {"ok": True, **ai.save_key(conn, body.get("api_key"))}
    except ai.AIError as exc:
        return _ai_error(exc)


def api_ai_key_clear(conn: sqlite3.Connection, body: dict | None = None) -> tuple[int, dict]:
    return 200, {"ok": True, **ai.clear_key(conn)}


def api_ai_models_refresh(conn: sqlite3.Connection, body: dict | None = None) -> tuple[int, dict]:
    try:
        return 200, {"ok": True, **ai.refresh_catalog(conn)}
    except ai.AIError as exc:
        return _ai_error(exc)


def api_ai_preferences(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    try:
        return 200, {"ok": True, **ai.set_preferences(conn, body.get("model"), body.get("effort"))}
    except ai.AIError as exc:
        return _ai_error(exc)


def api_ai_reviews_create(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    try:
        status, payload = ai.create_review(conn, body.get("round_id"), body.get("model"), body.get("effort"), guide_id=body.get("guide_id"))
        return status, {"ok": True, **payload}
    except ai.AIError as exc:
        return _ai_error(exc)


def api_ai_reviews_list(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    rid = _as_int(q, "round_id")
    if not rid:
        return _error("缺少 round_id")
    try:
        return 200, {"ok": True, "reviews": ai.list_reviews(conn, rid, _as_int(q, "limit", 10) or 10)}
    except ai.AIError as exc:
        return _ai_error(exc)


def api_ai_review_detail(conn: sqlite3.Connection, review_id: int) -> tuple[int, dict]:
    try:
        return 200, {"ok": True, "review": ai.get_review(conn, review_id)}
    except ai.AIError as exc:
        return _ai_error(exc)


def api_ai_coach_preview(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    """本地教练对照事实预览：只读本机数据，不调用模型、不产生费用。"""
    try:
        return 200, {"ok": True, **coach.preview(conn, q.get("guide_id"), q.get("days", coach.DEFAULT_DAYS))}
    except ai.AIError as exc:
        return _ai_error(exc)


def api_ai_group_reviews_create(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    try:
        status, payload = group_ai.create_group_review(conn, body)
        return status, {"ok": True, **payload}
    except ai.AIError as exc:
        return _ai_error(exc)


def api_ai_group_reviews_list(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    try:
        reviews = group_ai.list_group_reviews(
            conn, kind=q.get("kind") or None, project_id=_as_int(q, "project_id"),
            period_type=q.get("period_type") or None, limit=_as_int(q, "limit", 30) or 30,
        )
        return 200, {"ok": True, "reviews": reviews}
    except ai.AIError as exc:
        return _ai_error(exc)


def api_ai_group_review_detail(conn: sqlite3.Connection, review_id: int) -> tuple[int, dict]:
    try:
        return 200, {"ok": True, "review": group_ai.get_group_review(conn, review_id)}
    except ai.AIError as exc:
        return _ai_error(exc)


def api_ai_period_workspace(conn: sqlite3.Connection) -> tuple[int, dict]:
    return 200, {"ok": True, **group_ai.period_workspace(conn)}


def api_ai_period_options(conn: sqlite3.Connection, q: dict) -> tuple[int, dict]:
    try:
        items = group_ai.period_options(conn, q.get("project_id"), q.get("period_type"), _as_int(q, "limit", 12) or 12)
        return 200, {"ok": True, "periods": items}
    except ai.AIError as exc:
        return _ai_error(exc)


def api_ai_period_subscription(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    try:
        return 200, group_ai.set_subscription(conn, body.get("project_id"), body.get("period_type"), bool(body.get("enabled")))
    except ai.AIError as exc:
        return _ai_error(exc)


def api_ai_period_skip(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    try:
        return 200, group_ai.skip_period(conn, body.get("project_id"), body.get("period_type"), body.get("period_start"))
    except ai.AIError as exc:
        return _ai_error(exc)


def _auto_review_busy() -> bool:
    """正在录制或游戏在前台时，自动复盘等待（检测失败按不忙处理）。"""
    try:
        if capture.get_manager().state().get("recording"):
            return True
        return capture.foreground_game() is not None
    except Exception:
        return False


def _auto_review_workspace(conn: sqlite3.Connection) -> dict:
    return auto_review.workspace(conn, busy=_auto_review_busy())


def api_ai_auto_workspace(conn: sqlite3.Connection) -> tuple[int, dict]:
    return 200, {"ok": True, **_auto_review_workspace(conn)}


def api_ai_auto_settings(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    try:
        auto_review.save_settings(conn, body)
        return 200, {"ok": True, **_auto_review_workspace(conn)}
    except ai.AIError as exc:
        return _ai_error(exc)
    except ValueError as exc:
        return _error(str(exc), 400)


def api_ai_auto_rule_save(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    try:
        auto_review.save_rule(conn, body)
        return 200, {"ok": True, **_auto_review_workspace(conn)}
    except ai.AIError as exc:
        return _ai_error(exc)
    except ValueError as exc:
        return _error(str(exc), 400)


def api_ai_auto_rule_delete(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    try:
        auto_review.delete_rule(conn, body.get("id") if isinstance(body, dict) else None)
        return 200, {"ok": True, **_auto_review_workspace(conn)}
    except ai.AIError as exc:
        return _ai_error(exc)
    except ValueError as exc:
        return _error(str(exc), 400)


def api_ai_auto_import_guide(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    try:
        data = auto_review.import_guide(conn, body.get("guide_id") if isinstance(body, dict) else None)
        return 200, {"ok": True, "imported": data.get("imported", []), **_auto_review_workspace(conn)}
    except ai.AIError as exc:
        return _ai_error(exc)
    except ValueError as exc:
        return _error(str(exc), 400)


def api_ai_latest_report(conn: sqlite3.Connection) -> tuple[int, dict]:
    return 200, {"ok": True, **group_ai.latest_report(conn)}


def api_move_data_dir(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    raw = str(body.get("path") or "").strip()
    if not raw:
        return _error("请输入新的数据目录")
    if capture._manager and capture._manager.state().get("recording"):
        return _error("正在录制游戏，请先结束本局再迁移数据目录")
    try:
        result = db.move_data_dir(raw)
        if result.get("moved") and result.get("old_dir"):
            # 主日志的文件句柄仍在旧目录；先改到新目录，再由后台关闭旧界面缓存并删除旧目录。
            datamove.redirect_file_logging()
            datamove.schedule_cleanup(result["old_dir"], reopen_ui=True)
            result = {**result, "old_cleanup": "scheduled"}
        return 200, {"ok": True, **result}
    except ValueError as exc:
        return _error(str(exc), 400)
    except (OSError, sqlite3.Error) as exc:
        return _error(f"迁移失败：{exc}", 500)


def _flatten_rounds(conn: sqlite3.Connection, project_id: int | None = None, game: str | None = None) -> list[dict]:
    rounds = analytics.query_rounds(conn, project_id=project_id, game=game)
    common_keys = ["accuracy", "kills", "shots", "hits", "avg_kill_time", "kills_per_sec", "targets", "damage", "reaction_time"]
    for r in rounds:
        for key in common_keys:
            m = r["metrics"].get(key)
            r[f"m_{key}"] = m["value"] if m and m["state"] == "confirmed" else None
    return rounds


def export_csv(conn: sqlite3.Connection, q: dict) -> tuple[int, bytes, str, str]:
    rounds = _flatten_rounds(conn, _as_int(q, "project_id"), _game(q))
    buf = io.StringIO(newline="")
    fields = ["id", "uid", "game", "project_name", "started_at", "ended_at", "local_date", "duration_ms", "score", "status",
              "m_accuracy", "m_kills", "m_shots", "m_hits", "m_avg_kill_time", "m_kills_per_sec", "m_targets", "m_damage", "m_reaction_time",
              "tags", "notes", "video_state", "pinned", "auto_keep"]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for r in rounds:
        row = {k: r.get(k) for k in fields}
        row["tags"] = ",".join(r["tags"])
        row["auto_keep"] = ",".join(r["auto_keep"])
        writer.writerow(row)
    return 200, ("\ufeff" + buf.getvalue()).encode("utf-8"), "text/csv; charset=utf-8", f"aimlog-rounds-{time.strftime('%Y%m%d')}.csv"


def export_backup(conn: sqlite3.Connection, q: dict) -> tuple[int, bytes, str, str]:
    include_videos = str(q.get("videos") or "0") in ("1", "true", "yes")
    backup_path = db.backup_database()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        # Use the consistent SQLite backup (includes WAL changes); the live DB file
        # alone may not yet contain recent writes while WAL mode is active.
        zf.write(backup_path, "aimlog.db")
        rounds = analytics.query_rounds(conn)
        zf.writestr("rounds.json", json.dumps(_json_safe(rounds), ensure_ascii=False, indent=2))
        zf.writestr("manifest.json", json.dumps({"version": APP_VERSION, "exported_at": timeutil.utc_now_iso(), "videos": include_videos}, ensure_ascii=False))
        guide_root = paths.get_data_dir() / guides.GUIDE_DIRNAME
        if guide_root.is_dir():
            for p in sorted(guide_root.glob("*.json")):
                if p.is_file():
                    zf.write(p, str(Path(guides.GUIDE_DIRNAME) / p.name))
            # 视频精讲 sidecar 很小，跟训练法一起备份；视频/关键帧不默认放进备份。
            breakdown_root = guide_root / guides.BREAKDOWN_DIRNAME
            if breakdown_root.is_dir():
                for p in sorted(breakdown_root.glob("*.json")):
                    if p.is_file():
                        zf.write(p, str(Path(guides.GUIDE_DIRNAME) / guides.BREAKDOWN_DIRNAME / p.name))
        if include_videos:
            media_root = paths.get_data_dir() / "media"
            if media_root.is_dir():
                for p in media_root.rglob("*"):
                    if p.is_file():
                        zf.write(p, str(Path("media") / p.relative_to(media_root)))
    return 200, buf.getvalue(), "application/zip", f"aimlog-backup-{time.strftime('%Y%m%d-%H%M%S')}.zip"


def api_ocr_run(conn: sqlite3.Connection, body: dict) -> tuple[int, dict]:
    try:
        rid = int(body.get("round_id"))
    except (TypeError, ValueError):
        return _error("缺少 round_id")
    image = body.get("image_path")
    if not image:
        r = conn.execute("SELECT screenshot_path FROM rounds WHERE id = ?", (rid,)).fetchone()
        if not r or not r["screenshot_path"]:
            return _error("没有可识别的截图")
        image = paths.get_data_dir() / r["screenshot_path"]
    try:
        result = ocr.ocr_round_image(conn, rid, image, save_screenshot=bool(body.get("save_screenshot")))
    except Exception as exc:
        return _error(f"识别失败：{exc}", 500)
    return 200, {"ok": True, **result, "round": analytics.get_round(conn, rid)}


def api_ocr_window_capture(conn: sqlite3.Connection, rid: int) -> tuple[int, dict]:
    r = conn.execute("SELECT id FROM rounds WHERE id = ?", (rid,)).fetchone()
    if not r:
        return _error("对局不存在", 404)
    info = capture.foreground_game()
    if not info:
        return _error("当前前台不是 Aimlabs 或 KovaaK's 窗口")
    out = paths.media_dir("screenshots") / f"round-{rid}-{int(time.time())}.png"
    helper = paths.HELPERS_DIR / "截取窗口.ps1"
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(helper), "-Hwnd", str(info["hwnd"]), "-OutFile", str(out)],
            capture_output=True, timeout=20, creationflags=capture.CREATE_NO_WINDOW,
        )
        if proc.returncode != 0 or not out.is_file():
            return _error("没有截到游戏结算窗口")
        result = ocr.ocr_round_image(conn, rid, out, save_screenshot=False)
        # Move screenshot into the media area and attach it as evidence.
        dest = paths.media_dir("screenshots") / f"round-{rid}-summary-{int(time.time())}.png"
        out.replace(dest)
        rel = str(dest.relative_to(paths.get_data_dir())).replace("\\", "/")
        conn.execute("UPDATE rounds SET screenshot_path = COALESCE(screenshot_path, ?) WHERE id = ?", (rel, rid))
        conn.commit()
        return 200, {"ok": True, **result, "round": analytics.get_round(conn, rid)}
    except Exception as exc:
        return _error(f"截图或识别失败：{exc}", 500)


class AimLogHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    server_version = "AimLog/" + APP_VERSION

    def log_message(self, fmt: str, *args: Any) -> None:
        # Logging every static asset to stderr is noisy under pythonw.
        return

    def _send_json(self, status: int, payload: dict) -> None:
        data = json.dumps(_json_safe(payload), ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if length > 4_000_000:
            raise ValueError("request too large")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            return {}

    def _send_bytes(self, data: bytes, content_type: str, download_name: str | None = None) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if download_name:
            self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _serve_static(self, rel: str) -> None:
        base = paths.STATIC_DIR.resolve()
        path = (base / rel.lstrip("/")).resolve()
        if not path.is_file() or not path.is_relative_to(base):
            self.send_error(404)
            return
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if path.suffix == ".woff2":
            ctype = "font/woff2"
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _serve_path_range(self, path: Path, ctype: str, *, cache: str = "no-store") -> None:
        """Serve one local file with single-range support (200/206/416), shared by clip/guide media."""
        size = path.stat().st_size
        start, end = 0, size - 1
        status = 200
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), size - 1)
                else:
                    suffix = int(m.group(2))
                    start = max(0, size - suffix) if suffix > 0 else size
                if start > end or start >= size or size == 0:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                status = 206
        self.send_response(status)
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1 if size else 0))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        if size == 0:
            return
        try:
            with path.open("rb") as fh:
                fh.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = fh.read(min(262144, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _serve_media(self, rel: str) -> None:
        # 仅允许数据目录下 media/ 内的对局媒体，避免 ../ 读到数据库、训练法或教练资料。
        base = (paths.get_data_dir() / "media").resolve()
        if rel.startswith("media/"):
            rel = rel[len("media/"):]
        try:
            path = (base / rel).resolve()
        except OSError:
            self.send_error(404)
            return
        if not path.is_file() or not path.is_relative_to(base):
            self.send_error(404)
            return
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if path.suffix.lower() in (".mp4", ".ts"):
            ctype = "video/mp4" if path.suffix.lower() == ".mp4" else "video/mp2t"
        self._serve_path_range(path, ctype)

    def _serve_guide_video(self, guide_id: str) -> None:
        guide = guides.find_guide(guide_id)
        if guide is None:
            self.send_error(404)
            return
        breakdown, _err = guides.load_breakdown(guide)
        path = guides.breakdown_video_path(guide, breakdown) if breakdown else None
        if path is None:
            self.send_error(404)
            return
        ctype = "video/webm" if path.suffix.lower() == ".webm" else "video/mp4"
        self._serve_path_range(path, ctype)

    def _serve_guide_frame(self, guide_id: str, name: str) -> None:
        guide = guides.find_guide(guide_id)
        breakdown = guides.load_breakdown(guide)[0] if guide else None
        path = guides.breakdown_frame_path(guide, breakdown, name) if (guide and breakdown) else None
        if path is None:
            self.send_error(404)
            return
        ctype = {
            ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".png": "image/png", ".webp": "image/webp",
        }.get(path.suffix.lower())
        if not ctype:
            self.send_error(404)
            return
        self._serve_path_range(path, ctype)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        q = {k: v[-1] for k, v in urllib.parse.parse_qs(parsed.query, keep_blank_values=True).items()}
        path = urllib.parse.unquote(parsed.path)
        if path == "/":
            self._serve_static("首页.html")
            return
        if path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
            return
        if path.startswith("/media/"):
            # local URL uses /media/media/clips/... or /media/clips/...
            rel = path[len("/media/"):]
            if not rel.startswith("media/"):
                rel = "media/" + rel
            self._serve_media(rel)
            return
        m = re.fullmatch(r"/api/training-guides/([a-z][a-z0-9_-]{1,39})/video", path)
        if m:
            self._serve_guide_video(m.group(1))
            return
        m = re.fullmatch(r"/api/training-guides/([a-z][a-z0-9_-]{1,39})/video/frame/([^/]+)", path)
        if m:
            self._serve_guide_frame(m.group(1), m.group(2))
            return
        if path == "/api/health":
            self._send_json(200, {"ok": True, "version": APP_VERSION})
            return
        conn = db.connect()
        try:
            if path == "/api/bootstrap":
                status, payload = api_bootstrap(conn)
            elif path == "/api/overview":
                status, payload = api_overview(conn, q)
            elif path == "/api/projects":
                status, payload = api_projects(conn, q)
            elif path == "/api/trend":
                status, payload = api_trend(conn, q)
            elif path == "/api/volume":
                status, payload = api_volume(conn, q)
            elif path == "/api/rounds":
                status, payload = api_rounds(conn, q)
            elif re.fullmatch(r"/api/rounds/\d+", path):
                status, payload = api_round_detail(conn, int(path.rsplit("/", 1)[1]))
            elif re.fullmatch(r"/api/rounds/\d+/performance", path):
                status, payload = api_round_performance(conn, int(path.split("/")[3]))
            elif re.fullmatch(r"/api/rounds/\d+/motion", path):
                status, payload = api_round_motion(conn, int(path.split("/")[3]))
            elif path == "/api/summary":
                status, payload = api_summary(conn, q)
            elif path == "/api/calendar":
                status, payload = api_calendar(conn, q)
            elif path == "/api/sessions":
                status, payload = api_sessions(conn, q)
            elif path == "/api/goals":
                status, payload = api_goals(conn, q)
            elif path == "/api/plans":
                status, payload = api_plans(conn, q)
            elif path == "/api/training-guides":
                status, payload = api_training_guides(conn, q)
            elif re.fullmatch(r"/api/training-guides/[a-z][a-z0-9_-]{1,39}", path):
                status, payload = api_training_guide_detail(conn, path.rsplit("/", 1)[1])
            elif path == "/api/retention":
                status, payload = api_retention(conn, q)
            elif path == "/api/retention/preview":
                status, payload = api_retention_preview(conn, q)
            elif path == "/api/settings":
                status, payload = api_settings(conn)
            elif path == "/api/ai/config":
                status, payload = api_ai_config(conn)
            elif path == "/api/ai/reviews":
                status, payload = api_ai_reviews_list(conn, q)
            elif re.fullmatch(r"/api/ai/reviews/\d+", path):
                status, payload = api_ai_review_detail(conn, int(path.rsplit("/", 1)[1]))
            elif path == "/api/ai/coach/preview":
                status, payload = api_ai_coach_preview(conn, q)
            elif path == "/api/ai/group-reviews":
                status, payload = api_ai_group_reviews_list(conn, q)
            elif re.fullmatch(r"/api/ai/group-reviews/\d+", path):
                status, payload = api_ai_group_review_detail(conn, int(path.rsplit("/", 1)[1]))
            elif path == "/api/ai/period-reviews/workspace":
                status, payload = api_ai_period_workspace(conn)
            elif path == "/api/ai/period-reviews/options":
                status, payload = api_ai_period_options(conn, q)
            elif path == "/api/ai/auto-reviews":
                status, payload = api_ai_auto_workspace(conn)
            elif path == "/api/ai/latest-report":
                status, payload = api_ai_latest_report(conn)
            elif path == "/api/capture/state":
                status, payload = 200, {"ok": True, **capture.get_manager().state()}
            elif path == "/api/capture/status":
                status, payload = 200, {"ok": True, "enabled": db.get_setting_bool(conn, "capture_enabled", True), **capture.get_manager().state()}
            elif path == "/api/export/rounds.csv":
                status, data, ctype, name = export_csv(conn, q)
                self._send_bytes(data, ctype, name)
                return
            elif path == "/api/export/backup.zip":
                status, data, ctype, name = export_backup(conn, q)
                self._send_bytes(data, ctype, name)
                return
            elif path == "/api/retention/items":
                status, payload = api_retention(conn, q)
            else:
                status, payload = _error("not found", 404)
            self._send_json(status, payload)
        except Exception as exc:
            self._send_json(500, {"ok": False, "error": str(exc)})
        finally:
            conn.close()

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        q = {k: v[-1] for k, v in urllib.parse.parse_qs(parsed.query, keep_blank_values=True).items()}
        path = urllib.parse.unquote(parsed.path)
        try:
            body = self._read_json()
        except ValueError as exc:
            self._send_json(413, {"ok": False, "error": str(exc)})
            return
        conn = db.connect()
        try:
            if path == "/api/scan":
                status, payload = api_scan(conn, body)
            elif path == "/api/settings":
                status, payload = api_settings(conn, {"action": "update", "values": body.get("values") or body})
            elif path == "/api/settings/data-dir":
                status, payload = api_move_data_dir(conn, body)
            elif path == "/api/ai/key":
                status, payload = api_ai_key(conn, body)
            elif path == "/api/ai/key/clear":
                status, payload = api_ai_key_clear(conn, body)
            elif path == "/api/ai/models/refresh":
                status, payload = api_ai_models_refresh(conn, body)
            elif path == "/api/ai/preferences":
                status, payload = api_ai_preferences(conn, body)
            elif path == "/api/ai/reviews":
                status, payload = api_ai_reviews_create(conn, body)
            elif path == "/api/ai/group-reviews":
                status, payload = api_ai_group_reviews_create(conn, body)
            elif path == "/api/ai/period-reviews/subscription":
                status, payload = api_ai_period_subscription(conn, body)
            elif path == "/api/ai/period-reviews/skip":
                status, payload = api_ai_period_skip(conn, body)
            elif path == "/api/ai/auto-reviews/settings":
                status, payload = api_ai_auto_settings(conn, body)
            elif path == "/api/ai/auto-reviews/rules":
                status, payload = api_ai_auto_rule_save(conn, body)
            elif path == "/api/ai/auto-reviews/rules/delete":
                status, payload = api_ai_auto_rule_delete(conn, body)
            elif path == "/api/ai/auto-reviews/import-guide":
                status, payload = api_ai_auto_import_guide(conn, body)
            elif path == "/api/retention/choose":
                status, payload = api_retention_choose(conn, body)
            elif path == "/api/retention/options":
                status, payload = api_retention_options(conn, body)
            elif path == "/api/retention/periodic":
                status, payload = api_retention_periodic(conn, body)
            elif path == "/api/retention/preview":
                status, payload = api_retention_preview(conn, {**q, **body})
            elif re.fullmatch(r"/api/rounds/\d+/update", path):
                status, payload = api_round_update(conn, int(path.split("/")[3]), body)
            elif re.fullmatch(r"/api/rounds/\d+/favorite", path):
                status, payload = api_round_favorite(conn, int(path.split("/")[3]), body)
            elif re.fullmatch(r"/api/rounds/\d+/metric", path):
                status, payload = api_round_metric(conn, int(path.split("/")[3]), body)
            elif re.fullmatch(r"/api/rounds/\d+/confirm", path):
                status, payload = api_round_confirm_pending(conn, int(path.split("/")[3]))
            elif re.fullmatch(r"/api/rounds/\d+/delete", path):
                status, payload = api_round_delete(conn, int(path.split("/")[3]), body)
            elif path == "/api/goals":
                status, payload = api_goal_create(conn, body)
            elif re.fullmatch(r"/api/goals/\d+/delete", path):
                status, payload = api_goal_delete(conn, int(path.split("/")[3]))
            elif path == "/api/plans":
                status, payload = api_plan_create(conn, body)
            elif re.fullmatch(r"/api/plans/\d+/delete", path):
                status, payload = api_plan_delete(conn, int(path.split("/")[3]))
            elif re.fullmatch(r"/api/training-guides/[a-z][a-z0-9_-]{1,39}/reflections", path):
                status, payload = api_training_reflection_save(conn, path.split("/")[3], None, body)
            elif re.fullmatch(r"/api/training-guides/[a-z][a-z0-9_-]{1,39}/reflections/\d+/update", path):
                status, payload = api_training_reflection_save(conn, path.split("/")[3], int(path.split("/")[5]), body)
            elif re.fullmatch(r"/api/training-guides/[a-z][a-z0-9_-]{1,39}/reflections/\d+/delete", path):
                status, payload = api_training_reflection_delete(conn, path.split("/")[3], int(path.split("/")[5]))
            elif re.fullmatch(r"/api/ocr/\d+/run", path):
                status, payload = api_ocr_run(conn, {**body, "round_id": int(path.split("/")[3])})
            elif re.fullmatch(r"/api/ocr/\d+/window", path):
                status, payload = api_ocr_window_capture(conn, int(path.split("/")[3]))
            elif path == "/api/capture/enabled":
                db.set_setting(conn, "capture_enabled", "1" if body.get("enabled") else "0")
                conn.commit()
                if capture._manager:
                    capture._manager.wake()
                status, payload = 200, {"ok": True, "enabled": bool(body.get("enabled"))}
            elif path in ("/api/ui/show", "/api/ui/open-data"):
                try:
                    from . import 桌面 as desktop
                    if path.endswith("show"):
                        desktop.show_ui()
                    else:
                        desktop.open_data_dir()
                    status, payload = 200, {"ok": True}
                except Exception as exc:
                    status, payload = _error(str(exc), 500)
            elif path == "/api/app/quit":
                self._send_json(200, {"ok": True})
                if _quit_callback:
                    threading.Timer(0.2, _quit_callback).start()
                else:
                    os._exit(0)
                return
            else:
                status, payload = _error("not found", 404)
            self._send_json(status, payload)
        except Exception as exc:
            self._send_json(500, {"ok": False, "error": str(exc)})
        finally:
            conn.close()


def create_server(port: int | None = None) -> AimLogHTTPServer:
    global _server_ref
    port = port or int(os.environ.get("AIMLOG_PORT", DEFAULT_PORT))
    srv = AimLogHTTPServer(("127.0.0.1", port), Handler)
    _server_ref = srv
    return srv


def is_running(port: int | None = None) -> bool:
    import urllib.request

    port = port or int(os.environ.get("AIMLOG_PORT", DEFAULT_PORT))
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.2) as resp:
            return resp.status == 200
    except Exception:
        return False
