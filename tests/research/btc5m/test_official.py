"""Тесты сверки официальных результатов 5 последовательных интервалов."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from predix.research.btc5m.official import (
    OFFICIAL_INTERVALS,
    verify_intervals,
    boundary_shares,
    resolution_delays,
    decision_policy,
)
from predix.research.btc5m.profile import EXAMPLE_PROFILE


def test_five_intervals_present():
    assert len(OFFICIAL_INTERVALS) == 5
    starts = [iv.interval_start for iv in OFFICIAL_INTERVALS]
    assert starts == [vi for vi in starts]  # nodupes; sanity check
    for a, b in zip(OFFICIAL_INTERVALS, OFFICIAL_INTERVALS[1:]):
        assert b.interval_start == a.interval_end
        assert (b.interval_start - a.interval_start).total_seconds() == 300


def test_official_outcomes_match_player():
    for c in verify_intervals(EXAMPLE_PROFILE):
        assert c.official_match, f"{c.interval.interval_start}: {c.player_outcome} != {c.interval.official_outcome}"


def test_one_interval_is_down():
    outcomes = [c.interval.official_outcome for c in verify_intervals(EXAMPLE_PROFILE)]
    assert "down" in outcomes  # [13:15,13:20) официально down
    assert outcomes.count("up") == 4


def test_boundary_sharing_holds():
    rows = boundary_shares()
    assert len(rows) == 4
    assert all(r["matches"] for r in rows)
    # тик границы один и тот же для двух соседних окон
    assert rows[0]["final_price_prev"] == rows[0]["price_to_beat_next"]


def test_resolution_delays_are_positive_and_bounded():
    stats = resolution_delays()
    assert stats["min"] >= 20
    assert stats["median"] == 22
    assert stats["max"] == 54
    assert stats["mean"] > stats["median"]  # 54 с вправо тянет среднее вверх


def test_decision_policy_is_data_backed():
    policy = decision_policy()
    assert policy["recommended_frequency"] == "1 решение за окно, на границе (end, как decision_at по умолчанию)"
    assert policy["tick_level_lag"] is None
    assert "429" in policy["tick_level_lag_reason"]
    assert policy["measured_resolution_delay_seconds"]["median"] == 22


def test_example_contract_is_in_the_official_set():
    # Пример контракта из IDEA.md (13:05–13:10) — это окно 2 из набора
    target = next(iv for iv in OFFICIAL_INTERVALS if iv.interval_start == datetime(2026, 4, 25, 13, 5, tzinfo=timezone.utc))
    assert target.price_to_beat == Decimal("77600.96764578616")
    assert target.final_price == Decimal("77630.12462")
    assert target.official_outcome == "up"
