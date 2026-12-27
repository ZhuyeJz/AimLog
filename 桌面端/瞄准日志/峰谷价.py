"""DeepSeek API 峰谷价提醒（北京时间，内置 2026–2027 年法定节假日）。

价格和时段来自 DeepSeek 官方「模型 & 价格」页（2026-12-22 核对）：
- 高峰时段：北京时间周一至周五（不含中国法定节假日）9:00–12:00、14:00–18:00；
- 其余时间（工作日夜间/午间/清晨、周末、中国法定节假日全天）为空闲时段；
- 空闲时段价格为高峰时段的一半。实际扣费以 DeepSeek 官方账单为准。
法定节假日取自国务院办公厅 2026 年、2027 年放假安排通知。
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any

BEIJING = timezone(timedelta(hours=8))
PRICE_VERIFIED_AT = "2026-12-22"
PRICING_URL = "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"
HOLIDAY_YEARS = (2026, 2027)
PRICE_UNIT = "元 / 百万 tokens"

# 国务院办公厅 2026 年、2027 年部分节假日安排（只列放假日；周末调休上班日仍是周末，按官方“周一至周五”口径不属于高峰）。
_HOLIDAY_RANGES: dict[int, list[tuple[str, str]]] = {
    2026: [
        ("2026-01-01", "2026-01-03"),  # 元旦
        ("2026-02-15", "2026-02-23"),  # 春节
        ("2026-04-04", "2026-04-06"),  # 清明
        ("2026-05-01", "2026-05-05"),  # 劳动节
        ("2026-06-19", "2026-06-21"),  # 端午
        ("2026-09-25", "2026-09-27"),  # 中秋
        ("2026-10-01", "2026-10-07"),  # 国庆
    ],
    2027: [
        ("2027-01-01", "2027-01-03"),  # 元旦
        ("2027-02-05", "2027-02-13"),  # 春节
        ("2027-04-03", "2027-04-05"),  # 清明
        ("2027-05-01", "2027-05-05"),  # 劳动节
        ("2027-06-09", "2027-06-09"),  # 端午
        ("2027-09-15", "2027-09-15"),  # 中秋
        ("2027-10-01", "2027-10-07"),  # 国庆
    ],
}


def _holidays() -> set[date]:
    out: set[date] = set()
    for ranges in _HOLIDAY_RANGES.values():
        for a, b in ranges:
            d = date.fromisoformat(a)
            e = date.fromisoformat(b)
            while d <= e:
                out.add(d)
                d += timedelta(days=1)
    return out


HOLIDAYS = _holidays()

# 单位：元/百万 tokens；输入分缓存命中/未命中。高峰为空闲的 2 倍。
MODEL_PRICES: dict[str, dict[str, Any]] = {
    "deepseek-flash": {
        "name": "DeepSeek V4.1 Flash",
        "peak": {"input_cache_hit": 0.04, "input_cache_miss": 2.0, "output": 8.0},
        "offpeak": {"input_cache_hit": 0.02, "input_cache_miss": 1.0, "output": 4.0},
    },
    "deepseek-v4-pro": {
        "name": "DeepSeek V4 Pro",
        "peak": {"input_cache_hit": 0.30, "input_cache_miss": 9.0, "output": 27.0},
        "offpeak": {"input_cache_hit": 0.15, "input_cache_miss": 4.5, "output": 13.5},
    },
}


def _is_workday(d: date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS


def _next_workday(d: date) -> date:
    d = d + timedelta(days=1)
    while not _is_workday(d):
        d += timedelta(days=1)
    return d


def _fmt_change(dt: datetime, today: date) -> str:
    hm = dt.strftime("%H:%M")
    if dt.date() == today:
        return hm
    return f"{dt.month}月{dt.day}日 {hm}"


def period_at(now: datetime | None = None) -> dict[str, Any]:
    """给定时点（默认北京时间此刻）的峰谷状态与下一次切换时间。"""
    if now is None:
        now = datetime.now(BEIJING)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=BEIJING)
    else:
        now = now.astimezone(BEIJING)
    d = now.date()
    minute_of_day = now.hour * 60 + now.minute + now.second / 60.0
    workday = _is_workday(d)
    holiday = d in HOLIDAYS
    is_peak = False
    if workday:
        if 9 * 60 <= minute_of_day < 12 * 60:
            is_peak, reason, label = True, "工作日高峰时段（9:00–12:00）", "高峰时段"
            nxt = datetime.combine(d, dtime(12, 0), tzinfo=BEIJING)
            next_label = "12:00 起转为空闲时段（半价）"
        elif 14 * 60 <= minute_of_day < 18 * 60:
            is_peak, reason, label = True, "工作日高峰时段（14:00–18:00）", "高峰时段"
            nxt = datetime.combine(d, dtime(18, 0), tzinfo=BEIJING)
            next_label = "18:00 起转为空闲时段（半价）"
        elif 12 * 60 <= minute_of_day < 14 * 60:
            reason, label = "工作日午间空闲时段", "空闲时段（半价）"
            nxt = datetime.combine(d, dtime(14, 0), tzinfo=BEIJING)
            next_label = "14:00 起恢复高峰价"
        elif minute_of_day < 9 * 60:
            reason, label = "工作日清晨空闲时段", "空闲时段（半价）"
            nxt = datetime.combine(d, dtime(9, 0), tzinfo=BEIJING)
            next_label = "09:00 起恢复高峰价"
        else:
            reason, label = "工作日晚间空闲时段", "空闲时段（半价）"
            nd = _next_workday(d)
            nxt = datetime.combine(nd, dtime(9, 0), tzinfo=BEIJING)
            next_label = f"{_fmt_change(nxt, d)} 起恢复高峰价（周末与法定节假日前后的工作日）"
    else:
        if holiday:
            reason, label = "中国法定节假日全天空闲时段", "空闲时段（半价）"
        else:
            reason, label = "周末全天空闲时段", "空闲时段（半价）"
        nd = _next_workday(d)
        nxt = datetime.combine(nd, dtime(9, 0), tzinfo=BEIJING)
        next_label = f"{_fmt_change(nxt, d)} 起恢复高峰价"
    nxt = nxt.astimezone(BEIJING)
    minutes = max(0, int((nxt - now).total_seconds() // 60))
    return {
        "is_peak": is_peak,
        "period": "peak" if is_peak else "offpeak",
        "label": label,
        "reason": reason,
        "now": now.isoformat(timespec="seconds"),
        "next_change_at": nxt.isoformat(timespec="seconds"),
        "next_change_label": next_label,
        "next_change_text": _fmt_change(nxt, d),
        "minutes_until_change": minutes,
        "holiday_name": None,
        "calendar_note": (
            None if d.year in HOLIDAY_YEARS else f"内置法定节假日表只收录到 {max(HOLIDAY_YEARS)} 年，当前年份请以 DeepSeek 官方计费为准。"
        ),
    }


def pricing_info(now: datetime | None = None) -> dict[str, Any]:
    state = period_at(now)
    return {
        "currency": "CNY",
        "unit": PRICE_UNIT,
        "verified_at": PRICE_VERIFIED_AT,
        "source_url": PRICING_URL,
        "note": "空闲时段（周一至周五 9:00–12:00、14:00–18:00 以外，以及周末、中国法定节假日全天）价格约为高峰的 5 折。实际扣费以 DeepSeek 官方账单为准。",
        "known_models": MODEL_PRICES,
        "current": state,
    }
