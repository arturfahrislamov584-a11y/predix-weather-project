from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo


def _is_valid_local(local_dt: datetime, tz: ZoneInfo) -> bool:
    """True, если локальное время существует (не попало в пропуск перехода)."""
    roundtrip = local_dt.astimezone(timezone.utc).astimezone(tz)
    return roundtrip.replace(tzinfo=None) == local_dt.replace(tzinfo=None)


def _first_instant_of_local_day(day: date, tz: ZoneInfo) -> datetime:
    """Первый момент UTC, когда в зоне наступают локальные сутки ``day``.

    Обычно это локальная полночь. Если полночь не существует из-за перехода
    времени, границей становится сам момент перехода.
    """
    local_midnight = datetime.combine(day, time(0, 0), tzinfo=tz)
    if _is_valid_local(local_midnight, tz):
        # fold=0 — при неоднозначной полуночи берём более ранний момент UTC.
        return local_midnight.replace(fold=0).astimezone(timezone.utc)

    # Двоичный поиск по секундам между полуднем предыдущих суток и полуднем day.
    lo_local = datetime.combine(day - timedelta(days=1), time(12, 0), tzinfo=tz)
    hi_local = datetime.combine(day, time(12, 0), tzinfo=tz)
    lo = int(lo_local.astimezone(timezone.utc).timestamp())
    hi = int(hi_local.astimezone(timezone.utc).timestamp())
    while lo < hi:
        mid = (lo + hi) // 2
        if datetime.fromtimestamp(mid, tz=timezone.utc).astimezone(tz).date() >= day:
            hi = mid
        else:
            lo = mid + 1
    return datetime.fromtimestamp(lo, tz=timezone.utc)


def settlement_day_bounds(local_date: date, tz_name: str) -> tuple[datetime, datetime]:
    """Границы расчётных суток [start, end) в UTC по локальным правилам зоны."""
    tz = ZoneInfo(tz_name)
    start = _first_instant_of_local_day(local_date, tz)
    end = _first_instant_of_local_day(local_date + timedelta(days=1), tz)
    return start, end


def day_length_hours(local_date: date, tz_name: str) -> Decimal:
    """Длительность расчётных суток в часах (23, 24 или 25 при переходах)."""
    start, end = settlement_day_bounds(local_date, tz_name)
    seconds = Decimal(int((end - start).total_seconds()))
    return seconds / Decimal(3600)


def local_date_of(ts: datetime, tz_name: str) -> date:
    """Локальная дата момента времени (требуется aware datetime)."""
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise ValueError("naive datetime is not allowed: pass timezone-aware UTC timestamp")
    return ts.astimezone(ZoneInfo(tz_name)).date()
