"""Тесты профиля контракта (границы, правило равенства)."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from predix.research.btc5m.profile import (
    ContractProfile, EXAMPLE_PROFILE, WINDOW_SECONDS,
    EXAMPLE_START, EXAMPLE_END,
)


def test_example_contract_bounds():
    start, end = EXAMPLE_PROFILE.interval_bounds(EXAMPLE_START)
    assert start == EXAMPLE_START
    assert end == EXAMPLE_END
    assert (end - start).total_seconds() == WINDOW_SECONDS


def test_bounds_reject_non_five_minute_start():
    with pytest.raises(ValueError):
        EXAMPLE_PROFILE.interval_bounds(datetime(2026, 4, 25, 13, 7, tzinfo=timezone.utc))


def test_bounds_reject_fractional_minutes():
    with pytest.raises(ValueError):
        EXAMPLE_PROFILE.interval_bounds(datetime(2026, 4, 25, 13, 5, 30, tzinfo=timezone.utc))


def test_bounds_default_to_example_window():
    start, end = EXAMPLE_PROFILE.interval_bounds(datetime(2026, 4, 25, 13, 5, tzinfo=timezone.utc))
    assert (end - start).total_seconds() == 300


def test_outcome_equality_goes_up():
    profile = EXAMPLE_PROFILE
    assert profile.outcome_for(Decimal("77600.97"), Decimal("77600.97")) == "up"


def test_outcome_higher_goes_up_lower_goes_down():
    profile = EXAMPLE_PROFILE
    assert profile.outcome_for(Decimal("77600.97"), Decimal("77601.00")) == "up"
    assert profile.outcome_for(Decimal("77600.97"), Decimal("77599.00")) == "down"


def test_outcome_none_is_not_determined():
    profile = EXAMPLE_PROFILE
    assert profile.outcome_for(None, Decimal("1")) == "not_determined"
    assert profile.outcome_for(Decimal("1"), None) == "not_determined"


def test_profile_rejects_unknown_equality_rule():
    with pytest.raises(ValueError):
        ContractProfile(
            rules_url="u", interval_label="l", equality_rule="end_gt_start",
        )
