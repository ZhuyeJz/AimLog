from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone


def now_local() -> datetime:
    return datetime.now().astimezone()


def iso_local(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.isoformat(timespec="milliseconds")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def local_date(dt: datetime) -> str:
    return dt.astimezone().date().isoformat()


def local_dt_from_epoch(ms: float) -> datetime:
    return datetime.fromtimestamp(ms / 1000.0).astimezone()


def local_dt_from_naive(y: int, m: int, d: int, hh: int = 0, mm: int = 0, ss: int = 0, us: int = 0) -> datetime:
    # mktime interprets the wall-clock fields in the machine's current local zone.
    import time as _time

    ts = _time.mktime((y, m, d, hh, mm, ss, 0, 0, -1)) + us / 1_000_000
    return datetime.fromtimestamp(ts).astimezone()


def parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.astimezone()
        return d
    except ValueError:
        return None


def week_bounds(d: date) -> tuple[date, date]:
    start = d - timedelta(days=d.weekday())
    return start, start + timedelta(days=6)


def month_bounds(d: date) -> tuple[date, date]:
    start = d.replace(day=1)
    nxt = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return start, nxt - timedelta(days=1)


def year_bounds(d: date) -> tuple[date, date]:
    return d.replace(month=1, day=1), d.replace(month=12, day=31)


def period_bounds(kind: str, anchor: date) -> tuple[date, date, date, date]:
    """Return (cur_start, cur_end, prev_start, prev_end), all inclusive."""
    if kind == "day":
        s = e = anchor
        return anchor, anchor, anchor - timedelta(days=1), anchor - timedelta(days=1)
    if kind == "week":
        s, e = week_bounds(anchor)
        return s, e, s - timedelta(days=7), e - timedelta(days=7)
    if kind == "month":
        s, e = month_bounds(anchor)
        ps = (s - timedelta(days=1)).replace(day=1)
        pe = s - timedelta(days=1)
        return s, e, ps, pe
    if kind == "year":
        s, e = year_bounds(anchor)
        return s, e, date(s.year - 1, 1, 1), date(s.year - 1, 12, 31)
    raise ValueError(f"unknown period: {kind}")


def shift_anchor(kind: str, anchor: date, delta: int) -> date:
    if kind == "day":
        return anchor + timedelta(days=delta)
    if kind == "week":
        return anchor + timedelta(days=7 * delta)
    if kind == "month":
        y = anchor.year + (anchor.month - 1 + delta) // 12
        m = (anchor.month - 1 + delta) % 12 + 1
        dd = min(anchor.day, 28)
        return date(y, m, dd)
    if kind == "year":
        return date(anchor.year + delta, anchor.month, min(anchor.day, 28))
    raise ValueError(kind)
