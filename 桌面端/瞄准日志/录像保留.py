from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import 分析 as analytics, 周期 as periods, 数据库 as db, 路径 as paths, 时间工具 as timeutil

VALID_MODES = ("extremes", "extremes_recent", "all")
MODE_LABELS = {
    "extremes": "每个项目保留最高分和最低分",
    "extremes_recent": "极值 + 最近训练",
    "all": "全部保留",
}
KEEP_FLAGS = {
    "day": "retention_keep_day",
    "week": "retention_keep_week",
    "month": "retention_keep_month",
}
KEEP_LABELS = {
    "day": "每日最高/最低录像",
    "week": "每周最高/最低录像",
    "month": "每月最高/最低录像",
}
EXTRA_FLAGS = {
    "breakthroughs": "retention_keep_breakthroughs",
    "daily_best": "retention_keep_daily_best",
}


def keep_periods(conn: sqlite3.Connection) -> list[str]:
    return [pt for pt, key in KEEP_FLAGS.items() if db.get_setting_bool(conn, key, False)]


def keep_extras(conn: sqlite3.Connection) -> dict[str, bool]:
    """两个“额外长期保留”开关的当前保存值；默认关闭，旧库没有设置行也视为关闭。"""
    return {name: db.get_setting_bool(conn, key, False) for name, key in EXTRA_FLAGS.items()}


def _normalize_period_types(period_types) -> list[str]:
    return [pt for pt in periods.PERIOD_TYPES if pt in set(period_types or [])]


def _settings(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "mode": db.get_setting(conn, "retention_mode", "extremes"),
        "confirmed": db.get_setting_bool(conn, "retention_confirmed", False),
        "grace_hours": float(db.get_setting(conn, "retention_grace_hours", "24") or 24),
        "recent_days": int(float(db.get_setting(conn, "retention_recent_days", "7") or 7)),
        "keep_periods": keep_periods(conn),
        "keep_breakthroughs": db.get_setting_bool(conn, EXTRA_FLAGS["breakthroughs"], False),
        "keep_daily_best": db.get_setting_bool(conn, EXTRA_FLAGS["daily_best"], False),
    }


def classify(conn: sqlite3.Connection, *, mode: str | None = None, recent_days: int | None = None,
             grace_hours: float | None = None, now: datetime | None = None,
             keep_period_types: list[str] | None = None,
             keep_breakthroughs: bool | None = None,
             keep_daily_best: bool | None = None) -> dict:
    """Classify video-bearing rounds without changing anything.

    ``keep_breakthroughs`` / ``keep_daily_best`` 为 None 时读已保存设置；传入
    True/False 可用于草稿预览。所有保留规则都只是叠加原因，不改写主要 mode 的既有规则。
    """
    now = now or timeutil.now_local()
    cfg = _settings(conn)
    mode = mode or cfg["mode"]
    recent_days = cfg["recent_days"] if recent_days is None else recent_days
    grace_hours = cfg["grace_hours"] if grace_hours is None else grace_hours
    keep_period_types = cfg["keep_periods"] if keep_period_types is None else _normalize_period_types(keep_period_types)
    keep_breakthroughs = cfg["keep_breakthroughs"] if keep_breakthroughs is None else bool(keep_breakthroughs)
    keep_daily_best = cfg["keep_daily_best"] if keep_daily_best is None else bool(keep_daily_best)
    highs, lows = analytics.compute_extrema(conn)
    period_reasons = periods.extrema_index(conn, keep_period_types, now=now)["reasons"] if keep_period_types else {}
    # 历史突破的基线包含全部已确认分数（含无录像/已清理的旧纪录），但 reasons 只含仍有录像的突破局。
    breakthrough_reasons = periods.breakthrough_index(conn)["reasons"] if keep_breakthroughs else {}
    daily_best_reasons = periods.daily_best_index(conn)["reasons"] if keep_daily_best else {}
    rows = conn.execute(
        """
        SELECT r.id, r.uid, r.project_id, r.local_date, r.ended_at, r.score, r.score_state,
               r.video_path, r.video_state, r.pinned, r.cleanup_after, r.auto_keep,
               p.name AS project_name, p.game AS game
        FROM rounds r JOIN projects p ON p.id = r.project_id
        WHERE r.video_state = 'available'
        ORDER BY r.ended_at DESC, r.id DESC
        """
    ).fetchall()
    recent_cutoff = now - timedelta(days=recent_days)
    items = []
    counts = {"best": 0, "worst": 0, "recent": 0, "pinned": 0, "held": 0, "to_clean": 0, "kept": 0, "all": len(rows),
              "period_kept": 0, "pb_breakthrough": 0, "daily_best_lock": 0, "extra_kept": 0}
    for r in rows:
        rid = int(r["id"])
        reasons: list[str] = []
        if rid in highs:
            reasons.append("best")
        if rid in lows:
            reasons.append("worst")
        p_reasons = periods.merge_reasons(period_reasons.get(rid, []))
        x_reasons = periods.merge_reasons(breakthrough_reasons.get(rid, []), daily_best_reasons.get(rid, []))
        # 同一局可能同时命中主要极值、周期极值和额外规则；原因去重、只占一份录像空间。
        reasons = periods.merge_reasons(reasons, p_reasons, x_reasons)
        ended = timeutil.parse_iso(r["ended_at"])
        if mode == "extremes_recent" and ended and ended >= recent_cutoff and "recent" not in reasons:
            reasons.append("recent")
        pinned = bool(r["pinned"])
        score_ready = r["score_state"] == "confirmed" and r["score"] is not None
        held = not score_ready
        if mode == "all":
            will_keep = True
            state = "keep_all"
        elif not score_ready:
            will_keep = True
            state = "held_pending"
        elif pinned or reasons:
            will_keep = True
            state = "pinned" if pinned else "kept"
        else:
            will_keep = False
            state = "eligible"
        cleanup_after = None
        if state == "eligible":
            cleanup_after = r["cleanup_after"] or (now + timedelta(hours=grace_hours)).isoformat(timespec="seconds")
        items.append(
            {
                "round_id": rid,
                "uid": r["uid"],
                "project_id": r["project_id"],
                "project_name": r["project_name"],
                "game": r["game"],
                "score": r["score"],
                "ended_at": r["ended_at"],
                "video_path": r["video_path"],
                "pinned": pinned,
                "reasons": reasons,
                "state": state,
                "will_keep": will_keep,
                "cleanup_after": cleanup_after,
            }
        )
        for reason in reasons:
            if reason in counts:
                counts[reason] += 1
        if pinned:
            counts["pinned"] += 1
        if p_reasons:
            counts["period_kept"] += 1
        if x_reasons:
            counts["extra_kept"] += 1
        if held:
            counts["held"] += 1
        if state == "eligible":
            counts["to_clean"] += 1
        if will_keep and mode != "all":
            counts["kept"] += 1
    return {
        "mode": mode,
        "confirmed": cfg["confirmed"],
        "recent_days": recent_days,
        "grace_hours": grace_hours,
        "counts": counts,
        "keep_periods": keep_period_types,
        "keep_breakthroughs": keep_breakthroughs,
        "keep_daily_best": keep_daily_best,
        "items": items,
        "now": now.isoformat(timespec="seconds"),
    }


def preview(conn: sqlite3.Connection, mode: str, *, keep_period_types: list[str] | None = None,
            keep_breakthroughs: bool | None = None, keep_daily_best: bool | None = None) -> dict:
    """按草稿选项预览；不写设置、不修改任何对局。省略的选项沿用已保存值。"""
    if mode not in VALID_MODES:
        raise ValueError("unknown retention mode")
    p = classify(
        conn, mode=mode, keep_period_types=keep_period_types,
        keep_breakthroughs=keep_breakthroughs, keep_daily_best=keep_daily_best,
    )
    return {
        "mode": mode,
        "mode_label": MODE_LABELS[mode],
        "counts": p["counts"],
        "items": p["items"],
        "keep_periods": p["keep_periods"],
        "keep_breakthroughs": p["keep_breakthroughs"],
        "keep_daily_best": p["keep_daily_best"],
    }


def apply(conn: sqlite3.Connection, *, now: datetime | None = None, dry_run: bool = False,
          commit: bool = True, allow_delete: bool = True) -> dict:
    """按当前保存的规则重算标签、缓冲期并清理到期录像。

    ``commit=False`` 供调用方把设置写入与本次 apply 放在同一事务里，最后统一提交；
    ``allow_delete=False`` 时即使缓冲期已过也不删除（首次确认保留方式的当次 apply）。
    """
    now = now or timeutil.now_local()
    cfg = _settings(conn)
    plan = classify(conn, now=now)
    cleaned: list[dict] = []
    queued: list[int] = []
    errors: list[dict] = []
    # Update derived labels for the UI. Keep manual pins out of auto_keep.
    for item in plan["items"]:
        rid = item["round_id"]
        conn.execute("UPDATE rounds SET auto_keep = ? WHERE id = ?", (json.dumps(item["reasons"]), rid))
        if item["state"] == "eligible" and cfg["confirmed"]:
            cleanup_after = item["cleanup_after"]
            due = timeutil.parse_iso(cleanup_after)
            # 首次确认的当次 apply 不删除任何旧视频：即使旧缓冲期已过，也从本次确认重新计缓冲期。
            if not allow_delete and due and now >= due:
                cleanup_after = (now + timedelta(hours=cfg["grace_hours"])).isoformat(timespec="seconds")
                item["cleanup_after"] = cleanup_after
                due = timeutil.parse_iso(cleanup_after)
            if not dry_run:
                conn.execute(
                    "UPDATE rounds SET cleanup_after = ?, cleanup_reason = ? WHERE id = ?",
                    (cleanup_after, "非极值录像，超过宽限期", rid),
                )
            if due and now >= due and allow_delete:
                if dry_run:
                    queued.append(rid)
                    continue
                p = paths.get_data_dir() / (item.get("video_path") or "") if item.get("video_path") else None
                try:
                    if p and p.is_file():
                        p.unlink()
                    conn.execute(
                        "UPDATE rounds SET video_state = 'removed', video_path = NULL, cleanup_after = NULL, updated_at = ? WHERE id = ?",
                        (timeutil.utc_now_iso(), rid),
                    )
                    db.log_change(conn, rid, "video", item.get("video_path"), None, "retention")
                    cleaned.append({"round_id": rid, "project": item["project_name"], "score": item["score"], "path": item.get("video_path")})
                except OSError as exc:
                    errors.append({"round_id": rid, "error": str(exc)})
        else:
            if not dry_run and (item["cleanup_after"] is None):
                conn.execute("UPDATE rounds SET cleanup_after = NULL, cleanup_reason = NULL WHERE id = ?", (rid,))
    # Clear auto_keep on non-video rows.
    conn.execute("UPDATE rounds SET auto_keep = '[]' WHERE video_state != 'available' AND auto_keep != '[]'")
    if not dry_run and commit:
        conn.commit()
    return {
        "mode": plan["mode"],
        "confirmed": plan["confirmed"],
        "keep_periods": plan["keep_periods"],
        "keep_breakthroughs": plan["keep_breakthroughs"],
        "keep_daily_best": plan["keep_daily_best"],
        "counts": plan["counts"],
        "cleaned": cleaned,
        "queued": queued,
        "errors": errors,
        "items": plan["items"],
    }


def choose_policy(conn: sqlite3.Connection, mode: str, *, periods=None, breakthroughs: bool | None = None,
                  daily_best: bool | None = None, audio_source: str | None = None) -> dict:
    """保存主要保留方式，可同时原子写入全部额外选项，然后只 apply 一次。

    所有参数先校验完再写入；mode/确认标记/录音来源/额外选项与 apply 的标签与清理
    都在**同一事务**中，最后只 commit 一次，避免先按主模式清理或先提交部分设置，
    导致本应被新规则保护的旧录像被提前删除。选项省略（None）保持已保存值，显式
    []/False 才清除；非首次仅改 mode 不会关闭已经开启的选项。首次确认策略的当次
    apply 不删除任何旧视频，只重算保护名单与缓冲期。
    """
    if mode not in VALID_MODES:
        raise ValueError("unknown retention mode")
    if audio_source is not None and audio_source not in ("game", "desktop"):
        raise ValueError("unknown audio source")
    chosen = _normalize_period_types(periods) if periods is not None else None
    if breakthroughs is not None and not isinstance(breakthroughs, bool):
        raise ValueError("breakthroughs 应为布尔值")
    if daily_best is not None and not isinstance(daily_best, bool):
        raise ValueError("daily_best 应为布尔值")
    first_choice = not db.get_setting_bool(conn, "retention_confirmed", False)
    db.set_setting(conn, "retention_mode", mode)
    db.set_setting(conn, "retention_confirmed", "1")
    if audio_source is not None:
        db.set_setting(conn, "capture_audio_source", audio_source)
    if chosen is not None:
        for pt, key in KEEP_FLAGS.items():
            db.set_setting(conn, key, "1" if pt in chosen else "0")
    if breakthroughs is not None:
        db.set_setting(conn, EXTRA_FLAGS["breakthroughs"], "1" if breakthroughs else "0")
    if daily_best is not None:
        db.set_setting(conn, EXTRA_FLAGS["daily_best"], "1" if daily_best else "0")
    try:
        result = apply(conn, commit=False, allow_delete=not first_choice)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return result


def set_mode(conn: sqlite3.Connection, mode: str) -> dict:
    if mode not in VALID_MODES:
        raise ValueError("unknown retention mode")
    db.set_setting(conn, "retention_mode", mode)
    db.set_setting(conn, "retention_confirmed", "1")
    try:
        result = apply(conn, commit=False)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return result


def set_keep_options(conn: sqlite3.Connection, *, period_types=None, breakthroughs: bool | None = None,
                     daily_best: bool | None = None) -> dict:
    """一次写入多个额外保留选项，然后只 apply 一次；不改变主要保留方式。

    省略（None）的项保持已保存值；显式传 False/[] 才是关闭。开启只增加保护；
    关闭后不再命中额外规则的录像按既有缓冲期重新判断，不会在本次调用里立即删除。
    """
    chosen = _normalize_period_types(period_types) if period_types is not None else None
    if breakthroughs is not None and not isinstance(breakthroughs, bool):
        raise ValueError("breakthroughs 应为布尔值")
    if daily_best is not None and not isinstance(daily_best, bool):
        raise ValueError("daily_best 应为布尔值")
    if chosen is not None:
        for pt, key in KEEP_FLAGS.items():
            db.set_setting(conn, key, "1" if pt in chosen else "0")
    if breakthroughs is not None:
        db.set_setting(conn, EXTRA_FLAGS["breakthroughs"], "1" if breakthroughs else "0")
    if daily_best is not None:
        db.set_setting(conn, EXTRA_FLAGS["daily_best"], "1" if daily_best else "0")
    try:
        result = apply(conn, commit=False)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"ok": True, **result, "periodic": periodic_summary(conn)}


def set_keep_periods(conn: sqlite3.Connection, period_types: list[str]) -> dict:
    """兼容旧调用：只写日、周、月极值选项；None 仍按“全部关闭”处理。"""
    return set_keep_options(conn, period_types=list(period_types or []))


def periodic_summary(conn: sqlite3.Connection, now: datetime | None = None) -> dict:
    """给设置页看的实际保护量和粗略空间预估（不是清理承诺）。"""
    now = now or timeutil.now_local()
    enabled = keep_periods(conn)
    plan = classify(conn, now=now)
    rows = conn.execute(
        "SELECT video_path FROM rounds WHERE video_state = 'available' AND video_path IS NOT NULL"
    ).fetchall()
    sizes: list[int] = []
    for r in rows:
        try:
            p = paths.get_data_dir() / str(r["video_path"])
            if p.is_file():
                sizes.append(p.stat().st_size)
        except OSError:
            pass
    avg_bytes = int(sum(sizes) / len(sizes)) if sizes else 0
    forecast_period = next((pt for pt in ("day", "week", "month") if pt in enabled), None)
    slots = 0
    if forecast_period:
        cutoff = now.date() - timedelta(days=27)
        candidates = conn.execute(
            "SELECT project_id, local_date FROM rounds WHERE video_state = 'available' AND local_date >= ?",
            (cutoff.isoformat(),),
        ).fetchall()
        seen = set()
        for r in candidates:
            key = (int(r["project_id"]), periods.period_start_for(forecast_period, r["local_date"]))
            seen.add(key)
        slots = len(seen)
    # 最近 28 天实际有录像的项目-周期数，折算成 30 天、每期最高+最低两段。
    monthly_clips = int(round(slots * (30.0 / 28.0) * 2)) if slots else 0
    monthly_bytes = monthly_clips * avg_bytes
    return {
        "enabled": enabled,
        "protected_rounds": int(plan["counts"].get("kept") or 0),
        "period_rounds": int(plan["counts"].get("period_kept") or 0),
        "avg_clip_bytes": avg_bytes,
        "estimated_monthly_clips": monthly_clips,
        "estimated_monthly_bytes": monthly_bytes,
        "forecast_period": forecast_period,
        "note": "按最近 28 天有录像的项目和周期推算；已同时开启每日时，周/月极值通常是其中一部分，不重复占空间。",
    }
