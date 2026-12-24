"""Проверки схемы релиза и сеанса: вместимость, границы, граничные состояния."""
from datetime import date, datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from predix.research.cinema.model import (
    ReleaseInfo,
    Session,
    gross_range,
    compare_to_official,
    local_service_time,
)

NY = ZoneInfo("America/New_York")


def _release(**overrides):
    data = dict(
        release_id="r1",
        title="Test Film",
        territory="US",
        currency="USD",
        wide_date=date(2026, 6, 14),
        timezone="America/New_York",
        expected_sessions=2,
    )
    data.update(overrides)
    return ReleaseInfo(**data)


def _session(**overrides):
    data = dict(
        session_id="s1",
        release_id="r1",
        theater_id="t1",
        starts_local=datetime(2026, 6, 14, 18, 0, tzinfo=NY),
        capacity=200,
        sold=100,
        blocked=40,
        unknown=10,
    )
    data.update(overrides)
    return Session(**data)


# --- сеансы: вместимость

def test_capacity_must_be_positive():
    with pytest.raises(ValidationError):
        _session(capacity=0)


def test_capacity_must_not_exceed_max():
    with pytest.raises(ValidationError):
        _session(capacity=10_001)


def test_sold_blocked_unknown_must_not_exceed_capacity():
    with pytest.raises(ValidationError):
        _session(capacity=100, sold=80, blocked=30, unknown=0)


def test_free_is_derived_not_entered():
    s = _session(capacity=200, sold=100, blocked=40, unknown=10)
    assert s.free == 50


def test_starts_local_must_be_timezone_aware():
    with pytest.raises(ValidationError):
        _session(starts_local=datetime(2026, 6, 14, 18, 0))


# --- релиз: консистентность официальных агрегатов

def test_first_weekend_cannot_exceed_total():
    with pytest.raises(ValidationError):
        _release(
            official_first_weekend_gross=Decimal("200_000"),
            official_total_gross=Decimal("150_000"),
        )


def test_currency_format():
    with pytest.raises(ValidationError):
        _release(currency="usd")


def test_timezone_must_be_known():
    with pytest.raises(ValidationError):
        _release(timezone="Mars/Olympus_Mons")


# --- перенос времени (UTC → зона кинотеатра)

def test_local_service_date_shifts_across_midnight():
    utc_boundary = datetime(2026, 6, 14, 2, 0, tzinfo=timezone.utc)
    local = local_service_time(utc_boundary, "America/New_York")
    assert local.date() == date(2026, 6, 13)  # предыдущая местная дата
    assert local.hour == 22 and local.minute == 0


def test_local_service_date_same_day_when_local():
    local_dt = datetime(2026, 12, 26, 18, 0, tzinfo=NY)
    assert local_service_time(local_dt, "America/New_York").date() == date(2026, 12, 26)


def test_service_date_method_on_session():
    s = _session()
    assert s.service_date("America/New_York") == date(2026, 6, 14)


# --- граница диапазона сборов

def test_gross_range_contains_boundary_values_inclusively():
    sessions = [_session(sold=50), _session(session_id="s2", sold=30)]
    rng = gross_range(sessions, Decimal("10"), Decimal("20"), "USD")
    assert rng.low == Decimal("800")   # 80 мест × 10
    assert rng.high == Decimal("1600")  # 80 × 20
    assert rng.contains(Decimal("800"))
    assert rng.contains(Decimal("1600"))
    assert rng.contains(Decimal("1000"))
    assert not rng.contains(Decimal("799.99"))
    assert not rng.contains(Decimal("1600.01"))


def test_gross_range_rejects_inverted_prices():
    with pytest.raises(ValueError):
        gross_range([_session()], Decimal("20"), Decimal("10"), "USD")


def test_compare_to_official_with_official_inside_range():
    rng = gross_range([_session(sold=100)], Decimal("12"), Decimal("20"), "USD")
    result = compare_to_official(rng, Decimal("1500"), "USD", "first weekend")
    assert result["status"] == "official-inside-range"


def test_compare_to_official_detects_above_range():
    rng = gross_range([_session(sold=100)], Decimal("12"), Decimal("20"), "USD")
    result = compare_to_official(rng, Decimal("2500"), "USD", "first weekend")
    assert result["status"] == "above-range"


def test_compare_to_official_reports_missing_official():
    rng = gross_range([_session(sold=100)], Decimal("12"), Decimal("20"), "USD")
    result = compare_to_official(rng, None, "USD")
    assert result["status"] == "no-official"


def test_compare_to_official_flags_currency_mismatch():
    rng = gross_range([_session(sold=100)], Decimal("12"), Decimal("20"), "USD")
    result = compare_to_official(rng, Decimal("1500"), "EUR")
    assert result["status"] == "currency-mismatch"
