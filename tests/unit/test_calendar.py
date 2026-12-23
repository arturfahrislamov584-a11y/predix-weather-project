from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from predix.domain.calendar import (
    day_length_hours,
    local_date_of,
    settlement_day_bounds,
)

UTC = timezone.utc
NY = "America/New_York"


def test_regular_day_is_24_hours():
    start, end = settlement_day_bounds(date(2026, 6, 15), NY)
    assert start == datetime(2026, 6, 15, 4, 0, tzinfo=UTC)
    assert end == datetime(2026, 6, 16, 4, 0, tzinfo=UTC)
    assert end - start == timedelta(hours=24)


def test_t02_spring_forward_day_is_23_hours():
    start, end = settlement_day_bounds(date(2026, 3, 8), NY)
    assert start == datetime(2026, 3, 8, 5, 0, tzinfo=UTC)
    assert end == datetime(2026, 3, 9, 4, 0, tzinfo=UTC)
    assert end - start == timedelta(hours=23)
    assert day_length_hours(date(2026, 3, 8), NY) == Decimal(23)


def test_t02_fall_back_day_is_25_hours():
    start, end = settlement_day_bounds(date(2026, 11, 1), NY)
    assert start == datetime(2026, 11, 1, 4, 0, tzinfo=UTC)
    assert end == datetime(2026, 11, 2, 5, 0, tzinfo=UTC)
    assert end - start == timedelta(hours=25)
    assert day_length_hours(date(2026, 11, 1), NY) == Decimal(25)


def test_t02_repeated_local_hour_is_distinguishable_by_utc():
    tz = ZoneInfo(NY)
    first = datetime(2026, 11, 1, 1, 30, tzinfo=tz, fold=0).astimezone(UTC)
    second = datetime(2026, 11, 1, 1, 30, tzinfo=tz, fold=1).astimezone(UTC)
    assert first == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    assert second == datetime(2026, 11, 1, 6, 30, tzinfo=UTC)
    assert first != second
    assert local_date_of(first, NY) == date(2026, 11, 1)
    assert local_date_of(second, NY) == date(2026, 11, 1)
    start, end = settlement_day_bounds(date(2026, 11, 1), NY)
    assert start <= first < end
    assert start <= second < end


def test_local_date_of_requires_aware_datetime():
    with pytest.raises(ValueError):
        local_date_of(datetime(2026, 11, 1, 1, 30), NY)
