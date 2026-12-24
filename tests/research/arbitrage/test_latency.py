"""Тесты сценария задержки (06 «Arbitrage»)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from predix.research.arbitrage.core import (
    AskLevel,
    OutcomeBook,
    OutcomeSpec,
    latency_scenarios_for_snapshots,
)
from predix.research.arbitrage.demo import demo_scan


def _specs():
    return [
        OutcomeSpec(
            outcome_id="O1", label="O1",
            lower=None, upper=Decimal("0"), lower_inclusive=False, upper_inclusive=True,
            unit="F", sort_order=1, token_yes="tok-O1",
            min_order_size=Decimal("5"), tick_size=Decimal("0.001"),
            fee_rate=Decimal("0"),
        ),
        OutcomeSpec(
            outcome_id="O2", label="O2",
            lower=Decimal("0"), upper=None, lower_inclusive=False, upper_inclusive=False,
            unit="F", sort_order=2, token_yes="tok-O2",
            min_order_size=Decimal("5"), tick_size=Decimal("0.001"),
            fee_rate=Decimal("0"),
        ),
    ]


def _book(outcome_id, price, size, ts):
    return OutcomeBook(
        outcome_id=outcome_id,
        token_id=f"tok-{outcome_id}",
        asks=[AskLevel(Decimal(price), Decimal(size))],
        best_ask=Decimal(price),
        fetched_at=ts,
        source_ts=None,
        book_hash="h",
        snapshot_kind="full",
        best_bid=None,
    )


def test_latency_scenario_shows_cost_delta():
    # Соседние снимки: цена выросла → стоимость по глубине выросла.
    specs = _specs()
    t0 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(minutes=30)
    books0 = {"O1": _book("O1", "0.40", "100", t0), "O2": _book("O2", "0.40", "100", t0)}
    books1 = {"O1": _book("O1", "0.50", "100", t1), "O2": _book("O2", "0.50", "100", t1)}
    scenarios = latency_scenarios_for_snapshots(
        specs, [100],
        [(t0.strftime("%Y-%m-%dT%H:%M:%SZ"), books0),
         (t1.strftime("%Y-%m-%dT%H:%M:%SZ"), books1)],
    )
    assert len(scenarios) == 1
    sc = scenarios[0]
    assert sc["delay_seconds"] == 1800.0
    s = sc["per_size"][0]
    assert s["cost_decision"] == Decimal("80.00")
    assert s["cost_execution"] == Decimal("100.00")
    assert s["delta"] == Decimal("20.00")
    assert s["relative_pct"] is not None and s["relative_pct"] > 0


def test_latency_scenario_needs_two_snapshots():
    specs = _specs()
    t0 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    books = {"O1": _book("O1", "0.40", "100", t0), "O2": _book("O2", "0.40", "100", t0)}
    scenarios = latency_scenarios_for_snapshots(
        specs, [5],
        [(t0.strftime("%Y-%m-%dT%H:%M:%SZ"), books)],
    )
    assert scenarios == []


def test_demo_latency_shows_slippage():
    result = demo_scan((100,))
    assert result["latency"]
    sc = result["latency"][0]
    s = sc["per_size"][0]
    assert s["size"] == Decimal("100")
    assert s["cost_decision"] == Decimal("103.00")
    assert s["cost_execution"] == Decimal("111.30")
    assert s["delta"] == Decimal("8.30")
    assert s["relative_pct"] is not None and s["relative_pct"] > 0
