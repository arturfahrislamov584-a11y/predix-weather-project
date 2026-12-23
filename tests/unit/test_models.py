from __future__ import annotations

from pathlib import Path

import pytest

from predix.models.mvp import (
    brier_multiclass,
    climatology_sample,
    crps_empirical,
    doy_distance,
    log_loss,
    outcome_probabilities_from_values,
    round_half_up,
)
from predix.storage.registry import Registry

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO_ROOT / "migrations" / "sqlite"


def outcomes():
    return [
        {"outcome_id": "a", "label": "≤57°F", "lower": None, "upper": 57},
        {"outcome_id": "b", "label": "58–59°F", "lower": 58, "upper": 59},
        {"outcome_id": "c", "label": "≥60°F", "lower": 60, "upper": None},
    ]


def test_round_half_up_and_probabilities_partition():
    assert round_half_up(57.5) == 58
    assert round_half_up(57.4) == 57
    assert round_half_up(-0.5) == -1  # half-up = от нуля, как ROUND_HALF_UP
    probs = outcome_probabilities_from_values([57, 58, 59, 60], outcomes())
    assert probs == [0.25, 0.5, 0.25]
    assert sum(probs) == pytest.approx(1.0)
    # непрерывное 57.6 округляется до 58 (допущение half-up)
    assert outcome_probabilities_from_values([57.6], outcomes()) == [0.0, 1.0, 0.0]


def test_metrics_basic():
    assert brier_multiclass([1.0, 0.0, 0.0], 0) == 0.0
    assert brier_multiclass([0.5, 0.5], 0) == pytest.approx(0.5)
    assert log_loss([0.5, 0.5], 1) == pytest.approx(0.693147, abs=1e-5)
    assert log_loss([0.0, 1.0], 0, clip=1e-6) == pytest.approx(-__import__("math").log(1e-6))
    # точечный CRPS: идеальный прогноз 0, сдвиг на 1
    assert crps_empirical([5.0], 5.0) == 0.0
    assert crps_empirical([5.0], 6.0) == pytest.approx(1.0)


def test_climatology_sample_is_strictly_past():
    from datetime import date

    actuals = {
        date(2025, 12, 20): 50.0,
        date(2025, 12, 21): 52.0,  # тот же день год назад — в окне
        date(2026, 1, 5): 40.0,
        date(2026, 6, 1): 80.0,
        date(2026, 12, 21): 55.0,  # сам оцениваемый день — недопустим
    }
    sample = climatology_sample(actuals, date(2026, 12, 21), half_window=15)
    assert set(sample) == {50.0, 52.0, 40.0}
    assert doy_distance(date(2026, 12, 31), date(2027, 1, 1)) == 1


def test_registry_market_and_job_helpers(tmp_path: Path):
    reg = Registry(tmp_path / "predix.db", migrations_dir=MIGRATIONS)
    book = {
        "timestamp": "1797970665743", "hash": "h1",
        "bids": [{"price": "0.5", "size": "10"}], "asks": [{"price": "0.54", "size": "5"}],
        "best_bid": "0.5", "best_ask": "0.54",
    }
    assert reg.upsert_market_snapshot(event_id="polymarket:1", outcome_id="m1", token_id="t1",
                                      side="YES", book=book, fetched_at="2026-12-23T00:00:00Z") == 1
    assert reg.upsert_market_snapshot(event_id="polymarket:1", outcome_id="m1", token_id="t1",
                                      side="YES", book=book, fetched_at="2026-12-23T00:00:00Z") == 0
    trade = {"condition_id": "0x", "token_id": "t1", "timestamp": 1, "proxy_wallet": "w",
             "side": "BUY", "size": 10, "price": 0.5}
    assert reg.insert_trades([trade]) == 1
    assert reg.insert_trades([trade]) == 0
    assert reg.upsert_price_point(token_id="t1", event_id="polymarket:1", outcome_id="m1",
                                  as_of="2026-12-22T17:00:00Z", ts=1, price="0.52",
                                  resolution_seconds=300, fetched_at="2026-12-23T00:00:00Z") == 1
    assert reg.upsert_daily_actual(station_id="KLGA", date="2026-12-21", tmax_f=53.0,
                                   n_values=28, max_time_local="2026-12-21 13:51",
                                   source="iem_asos") == 1
    assert reg.upsert_daily_actual(station_id="KLGA", date="2026-12-21", tmax_f=53.0,
                                   n_values=28, max_time_local="2026-12-21 13:51",
                                   source="iem_asos") == 0
    reg.start_job("daily", "2026-12-23")
    assert reg.get_job_run("daily", "2026-12-23")["status"] == "RUNNING"
    reg.finish_job("daily", "2026-12-23", "success", {"x": 1})
    assert reg.get_job_run("daily", "2026-12-23")["status"] == "success"
    counts = reg.counts()
    assert counts["market_snapshots"] == 1 and counts["market_trades"] == 1
    assert counts["market_price_points"] == 1 and counts["daily_actuals"] == 1
    reg.close()
