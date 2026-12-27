"""本机 Raw Input 动作证据：只给客观统计，不把速度当成真实力度。

数据源是 AimLog 自己在受支持游戏前台录制期间写下的相对鼠标位移与按钮位。
以每局开始/结束（本机时间）截取，计算点击前速度、峰值速度、停顿时间、
路径效率、短时反向等代理量。目标坐标/过冲判定不在本模块中伪造。
"""
from __future__ import annotations

import bisect
import math
import sqlite3
import statistics as st
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import 导入 as importer, 时间工具 as timeutil, 鼠标输入 as rawinput, 路径 as paths

DEFAULT_DPI = 1600.0
PRE_CLICK_WINDOW_US = 40_000
SPEED_WINDOW_US = 30_000
MOVING_SPEED_CM_S = 3.0
MIN_DIRECTION_PATH_CM = 0.05
DIRECTION_BIN_US = 20_000
REVERSAL_COSINE = -0.10  # 约 96° 以上


def _micros(iso: str | None) -> int | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timeutil.now_local().tzinfo)
    return int(round(dt.timestamp() * 1_000_000))


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, max(0, int(math.ceil(q * len(s))) - 1))]


def _stat(values: list[float], digits: int = 1) -> dict[str, Any]:
    if not values:
        return {"n": 0, "median": None, "p90": None, "max": None}
    return {
        "n": len(values),
        "median": round(st.median(values), digits),
        "p90": round(_pct(values, 0.9) or 0.0, digits),
        "max": round(max(values), digits),
    }


def _dpi_for_round(round_row: Any) -> tuple[float, str]:
    ref = round_row["source_ref"] if round_row is not None else ""
    if ref and Path(ref).is_file():
        try:
            footer = importer.parse_kovaaks_shot_rows(ref).get("footer") or {}
            value = float(str(footer.get("DPI", "")).strip())
            if value > 0 and math.isfinite(value):
                return value, "kovaaks_csv_footer"
        except Exception:
            pass
    return DEFAULT_DPI, "default_1600_estimate"


def _left_clicks(events: list[dict[str, Any]]) -> list[int]:
    out: list[int] = []
    for ev in events:
        if int(ev["buttons"]) & rawinput.RI_MOUSE_LEFT_BUTTON_DOWN:
            out.append(int(ev["unix_us"]))
    return out


def _motion_points(events: list[dict[str, Any]]) -> tuple[list[int], list[int], list[int], list[float]]:
    times: list[int] = []
    xs: list[int] = []
    ys: list[int] = []
    prefix = [0.0]
    for ev in events:
        dx, dy = int(ev.get("dx") or 0), int(ev.get("dy") or 0)
        if not dx and not dy:
            continue
        times.append(int(ev["unix_us"]))
        xs.append(dx)
        ys.append(dy)
        prefix.append(prefix[-1] + math.hypot(dx, dy))
    return times, xs, ys, prefix


def _path_between(times: list[int], prefix: list[float], t0: int, t1: int, *, end_inclusive: bool = True) -> float:
    if t1 < t0:
        return 0.0
    a = bisect.bisect_left(times, t0)
    b = bisect.bisect_right(times, t1) if end_inclusive else bisect.bisect_left(times, t1)
    return prefix[b] - prefix[a] if b > a else 0.0


def summarize_input(
    events: list[dict[str, Any]], start_us: int, end_us: int, *, dpi: float = DEFAULT_DPI,
    dpi_source: str = "default_1600_estimate",
) -> dict[str, Any]:
    """Summarize one round's relative mouse motion. Pure function for tests."""
    if end_us <= start_us:
        return {"available": False, "reason": "对局起止时间无效"}
    dpi = float(dpi) if dpi and math.isfinite(float(dpi)) and float(dpi) > 0 else DEFAULT_DPI
    cm_per_count = 2.54 / dpi
    ev = sorted((e for e in events if start_us <= int(e["unix_us"]) <= end_us), key=lambda x: int(x["unix_us"]))
    times, xs, ys, prefix = _motion_points(ev)
    clicks = _left_clicks(ev)
    if not ev:
        return {"available": False, "reason": "这一局时间范围内没有 Raw Input 记录"}
    if not clicks:
        return {"available": False, "reason": "Raw Input 记录里没有左键按下；可能过滤了鼠标或本局只用了其他输入"}

    def speed_for_window(t: int, window_us: int, lower: int) -> tuple[float, float]:
        lo = max(lower, t - window_us)
        path = _path_between(times, prefix, lo, t)
        cm_s = path * cm_per_count / (window_us / 1_000_000.0)
        return path, cm_s

    rows: list[dict[str, Any]] = []
    pre_speeds: list[float] = []
    peak_speeds: list[float] = []
    settles: list[float] = []
    efficiency: list[float] = []
    reversal_rows = 0
    moving_clicks = 0
    prev_click = start_us
    for idx, click in enumerate(clicks):
        interval_start = prev_click + 1 if idx else start_us
        recent_path, recent_speed = speed_for_window(click, PRE_CLICK_WINDOW_US, max(start_us, click - PRE_CLICK_WINDOW_US))
        is_moving = recent_speed >= MOVING_SPEED_CM_S
        if is_moving:
            moving_clicks += 1
        pre_speeds.append(recent_speed)
        # Find peak 30 ms trailing speed inside the interval ending at this click.
        lo_idx = bisect.bisect_right(times, interval_start)
        hi_idx = bisect.bisect_right(times, click)
        candidates = [t for t in times[lo_idx:hi_idx]]
        candidates.append(click)
        peak_speed = 0.0
        for t in candidates:
            path, cm_s = speed_for_window(t, SPEED_WINDOW_US, interval_start)
            if cm_s > peak_speed:
                peak_speed = cm_s
        # Time below threshold at the click, and how long since the last clearly fast moment.
        last_fast: int | None = None
        settle_lower = max(start_us, click - 200_000)
        settle_candidates = [t for t in times if settle_lower < t <= click] + [click]
        for t in settle_candidates:
            _, cm_s = speed_for_window(t, SPEED_WINDOW_US, settle_lower)
            if cm_s >= MOVING_SPEED_CM_S:
                last_fast = t
        settle_ms = None if (is_moving or last_fast is None) else max(0.0, (click - last_fast) / 1000.0)
        if settle_ms is not None:
            settles.append(settle_ms)
        # Path efficiency for this interval (distance over path length).
        net_dx = sum(x for t, x in zip(times, xs) if interval_start < t <= click)
        net_dy = sum(y for t, y in zip(times, ys) if interval_start < t <= click)
        interval_path = _path_between(times, prefix, interval_start, click)
        eff = min(1.0, math.hypot(net_dx, net_dy) / interval_path) if interval_path > 0 else None
        if eff is not None:
            efficiency.append(eff)
        # Direction reversals between significant consecutive 20 ms displacement bins.
        bins: dict[int, list[float]] = {}
        for t, dx, dy in zip(times, xs, ys):
            if interval_start < t <= click:
                k = (t - interval_start) // DIRECTION_BIN_US
                pair = bins.setdefault(k, [0.0, 0.0, 0.0])
                pair[0] += dx
                pair[1] += dy
                pair[2] += math.hypot(dx, dy)
        seq = []
        threshold_counts = max(4.0, MIN_DIRECTION_PATH_CM / cm_per_count)
        for k in sorted(bins):
            dx, dy, path = bins[k]
            if path >= threshold_counts:
                seq.append((k, dx, dy))
        rev = 0
        last_valid: tuple[int, float, float] | None = None
        for k, dx, dy in seq:
            if last_valid and k - last_valid[0] <= 5:
                a_norm = math.hypot(last_valid[1], last_valid[2])
                b_norm = math.hypot(dx, dy)
                if a_norm > 0 and b_norm > 0:
                    cos = (last_valid[1] * dx + last_valid[2] * dy) / (a_norm * b_norm)
                    if cos < REVERSAL_COSINE:
                        rev += 1
            last_valid = (k, dx, dy)
        if rev:
            reversal_rows += 1
        peak_speeds.append(peak_speed)
        rows.append({
            "n": idx + 1, "t_ms": round((click - start_us) / 1000.0),
            "pre_click_speed_cm_s": round(recent_speed, 1),
            "moving_at_click": is_moving,
            "peak_speed_cm_s": round(peak_speed, 1),
            "settle_ms": round(settle_ms, 1) if settle_ms is not None else None,
            "path_efficiency": round(eff, 3) if eff is not None else None,
            "short_reversals": rev,
        })
        prev_click = click

    total_path_cm = prefix[-1] * cm_per_count if prefix else 0.0
    duration_s = max(0.001, (end_us - start_us) / 1_000_000.0)
    act = [r for r in rows if r["peak_speed_cm_s"] >= MOVING_SPEED_CM_S]
    return {
        "available": True, "method": "raw_input_mouse_v1",
        "summary": {
            "clicks": len(clicks),
            "clicks_with_movement": len(act),
            "clicks_moving_at_click": moving_clicks,
            "clicks_moving_at_click_pct": round(100.0 * moving_clicks / len(clicks), 1),
            "pre_click_speed_cm_s": _stat(pre_speeds),
            "peak_speed_30ms_cm_s": _stat(peak_speeds),
            "settle_ms_when_stopped": _stat(settles),
            "path_efficiency": _stat(efficiency, 3),
            "clicks_with_short_reversal": reversal_rows,
            "clicks_with_short_reversal_pct": round(100.0 * reversal_rows / len(clicks), 1),
            "total_mouse_travel_cm": round(total_path_cm, 1),
            "mouse_travel_rate_cm_s": round(total_path_cm / duration_s, 1),
        },
        "clicks": rows,
        "calibration": {
            "dpi": dpi, "dpi_source": dpi_source, "cm_per_count": cm_per_count,
            "pre_click_window_ms": PRE_CLICK_WINDOW_US // 1000,
            "speed_window_ms": SPEED_WINDOW_US // 1000,
            "moving_threshold_cm_s": MOVING_SPEED_CM_S,
            "note": "cm 由 CSV DPI 配置估算（仅当 Raw Input 一计数等于该 DPI 的一英寸增量时成立）；不是屏幕像素、准星位移或物理握力。",
        },
        "limitations": [
            "Raw Input 是本机相对鼠标位移；换算 cm 使用 CSV 的 DPI，未做鼠标垫物理标定。",
            "没有物理测力计：peak speed 只是速度/用力度代理，不能直接说用了多少牛顿的力。",
            "单靠鼠标输入不能判定目标在哪、准星是否过冲/不足或是否应该移动中点击；这些需要同时看目标与准星位置。",
        ],
    }


def _session_for_round(conn: sqlite3.Connection, r: sqlite3.Row) -> sqlite3.Row | None:
    start_dt = timeutil.parse_iso(r["started_at"]) if r["started_at"] else None
    end_dt = timeutil.parse_iso(r["ended_at"]) if r["ended_at"] else None
    if not start_dt or not end_dt:
        return None
    rows = conn.execute(
        "SELECT * FROM capture_sessions WHERE game = ? AND started_at <= ? ORDER BY started_at DESC",
        (r["game"], r["ended_at"]),
    ).fetchall()
    now = timeutil.now_local()
    for s in rows:
        s_start = timeutil.parse_iso(s["started_at"])
        s_end = timeutil.parse_iso(s["ended_at"]) if s["ended_at"] else now
        if s_start and s_end and s_start <= start_dt + timedelta(seconds=3) and s_end >= end_dt + timedelta(seconds=1):
            return s
    return None


def input_file_for_round(conn: sqlite3.Connection, round_id: int) -> Path | None:
    r = conn.execute("SELECT * FROM rounds WHERE id = ?", (int(round_id),)).fetchone()
    if not r:
        return None
    s = _session_for_round(conn, r)
    if not s or not s["path"]:
        return None
    p = paths.get_data_dir(create=False) / Path(s["path"]).with_suffix(".input.bin")
    return p if p.is_file() else None


def round_motion(conn: sqlite3.Connection, round_id: int, *, refresh: bool = False) -> dict[str, Any]:
    r = conn.execute(
        "SELECT r.id, r.game, r.started_at, r.ended_at, r.source_ref FROM rounds r WHERE r.id = ?",
        (int(round_id),),
    ).fetchone()
    if not r:
        return {"available": False, "status": "missing_round", "reason": "对局不存在"}
    path = input_file_for_round(conn, round_id)
    if path is None:
        return {
            "available": False, "status": "missing_input",
            "reason": "这一局没有 Raw Input 轨迹。该功能从本机安装增强版之后的新录制会话开始采集，历史录像和未处于录制中的对局没有可补的鼠标数据。",
        }
    start_us, end_us = _micros(r["started_at"]), _micros(r["ended_at"])
    if start_us is None or end_us is None:
        return {"available": False, "status": "bad_time", "reason": "对局起止时间无效"}
    try:
        header, events = rawinput.read_log(path)
    except Exception as exc:
        return {"available": False, "status": "error", "reason": f"Raw Input 记录读取失败：{exc}"}
    dpi, dpi_source = _dpi_for_round(r)
    result = summarize_input(events, start_us, end_us, dpi=dpi, dpi_source=dpi_source)
    result["source"] = "AimLog 本机 Raw Input（仅游戏前台录制时采集，未上传）"
    result["raw_events"] = len(events)
    return result
