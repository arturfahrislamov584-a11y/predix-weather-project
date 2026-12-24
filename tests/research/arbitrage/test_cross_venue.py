"""Тесты межплощадочного сопоставления (Polymarket ↔ Kalshi)."""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from predix.research.arbitrage.core import AskLevel, open_readonly, load_real_scan
from predix.research.arbitrage.cross import (
    LegQuote,
    VenueMarket,
    cross_direction,
    cross_venue_availability,
    cross_venue_scan,
    market_from_db,
    match_venues,
    venue_inventory,
)
from predix.research.arbitrage.demo import (
    DEMO_CROSS_MARKET_A,
    DEMO_CROSS_MARKET_B,
    demo_cross_venue_scan,
    _demo_cross_outcomes,
)

ROOT = Path(__file__).resolve().parents[3]
DB = ROOT / "data" / "predix.db"


def _checks(verdict):
    return {c["name"]: c for c in verdict["checks"]}


def test_match_venues_synthetic_demo_is_verified():
    verdict = match_venues(DEMO_CROSS_MARKET_A, DEMO_CROSS_MARKET_B)
    assert verdict["verified"] is True
    assert verdict["blockers"] == []
    assert verdict["bracket_map"] == {"le_59": "le_59", "ge_60": "ge_60"}
    assert _checks(verdict)["venues_differ"]["status"] == "ok"


def test_match_venues_blocks_rules_not_verified():
    market_b = replace(DEMO_CROSS_MARKET_B, rules_status="RULES_PARSED")
    verdict = match_venues(DEMO_CROSS_MARKET_A, market_b)
    assert verdict["verified"] is False
    checks = _checks(verdict)
    assert checks["rules_b"]["status"] == "fail"
    assert "RULES_VERIFIED" in checks["rules_b"]["detail"]
    assert any("rules_b" in b for b in verdict["blockers"])


def test_match_venues_never_sets_rules_verified_itself():
    # Даже при полном совпадении остальных условий статус без источника не ок.
    market_a = replace(DEMO_CROSS_MARKET_A, rules_status=None)
    market_b = replace(DEMO_CROSS_MARKET_B, rules_status="DISCOVERED")
    verdict = match_venues(market_a, market_b)
    assert verdict["verified"] is False
    assert any("status=UNKNOWN" in b or "status=DISCOVERED" in b for b in verdict["blockers"])


@pytest.mark.parametrize(
    "field,value,check_name",
    [
        ("station_id", "KJFK", "station"),
        ("end_at", "2026-12-26T13:00:00Z", "end_at"),
        ("unit", "C", "unit"),
        ("aggregation", "min", "aggregation"),
        ("day_boundary", "utc_midnight", "day_boundary"),
        ("resolution_source", "other-source", "resolution_source"),
        ("void_policy", "other-void", "void_policy"),
        ("precision", 1, "precision"),
    ],
)
def test_match_venues_detects_mismatches(field, value, check_name):
    market_b = replace(DEMO_CROSS_MARKET_B, **{field: value})
    verdict = match_venues(DEMO_CROSS_MARKET_A, market_b)
    assert verdict["verified"] is False
    assert _checks(verdict)[check_name]["status"] == "fail"


def test_match_venues_unknown_when_resolution_source_missing():
    market_b = replace(DEMO_CROSS_MARKET_B, resolution_source=None)
    verdict = match_venues(DEMO_CROSS_MARKET_A, market_b)
    assert verdict["verified"] is False
    assert _checks(verdict)["resolution_source"]["status"] == "unknown"
    assert any("resolution_source" in w for w in verdict["warnings"])


def test_match_venues_detects_bracket_mismatch():
    outcomes = _demo_cross_outcomes()
    # Другая сетка: ≤58 и ≥59 (разбиение корректно, но диапазоны не совпадают).
    outcomes[0] = replace(outcomes[0], upper=Decimal("58"))
    outcomes[1] = replace(outcomes[1], lower=Decimal("59"))
    market_b = replace(DEMO_CROSS_MARKET_B, outcomes=outcomes)
    verdict = match_venues(DEMO_CROSS_MARKET_A, market_b)
    assert verdict["verified"] is False
    assert _checks(verdict)["brackets"]["status"] == "fail"
    assert verdict["bracket_map"] == {}


def test_demo_cross_venue_numbers_from_idea_table():
    result = demo_cross_venue_scan()
    scan = result["scan"]
    assert result["demo"] is True
    assert scan["match_verified"] is True
    assert scan["comparison_blocked"] is False
    d = scan["directions"]["a_yes_b_no"]
    assert d["total_cost"] == Decimal("930.00")
    assert d["total_fee"] == Decimal("0.00")
    assert d["hedged_size"] == Decimal("1000")
    assert d["worst_payout"] == Decimal("1000")
    assert d["explicit_edge"] == Decimal("70.00")
    assert d["explicit_edge_pct_of_cost"].quantize(Decimal("0.01")) == Decimal("7.53")
    rev = scan["directions"]["b_yes_a_no"]
    assert rev["total_cost"] == Decimal("1090.00")
    assert rev["explicit_edge"] == Decimal("-90.00")
    assert rev["explicit_edge_pct_of_cost"].quantize(Decimal("0.01")) == Decimal("-8.26")


def test_cross_direction_applies_depth_and_fees():
    yes_leg = LegQuote(
        "polymarket", "YES",
        asks=[AskLevel(Decimal("0.40"), Decimal("60")), AskLevel(Decimal("0.50"), Decimal("40"))],
        fee_rate=Decimal("0.01"),
    )
    no_leg = LegQuote(
        "kalshi", "NO",
        asks=[AskLevel(Decimal("0.50"), Decimal("100"))],
        fee_rate=Decimal("0.01"),
    )
    d = cross_direction(yes_leg, no_leg, 100, match_verified=True)
    # YES: 60×0,40 + 40×0,50 = 44,00; комиссия 0,144 + 0,100 = 0,244.
    # NO: 100×0,50 = 50,00; комиссия 0,250.
    assert d["yes"]["cost_pre_fee"] == Decimal("44.00")
    assert d["yes"]["fee"] == Decimal("0.244")
    assert d["yes"]["total_cost"] == Decimal("44.244")
    assert d["no"]["total_cost"] == Decimal("50.250")
    assert d["total_fee"] == Decimal("0.494")
    assert d["total_cost"] == Decimal("94.494")
    assert d["hedged_size"] == Decimal("100")
    assert d["explicit_edge"] == Decimal("5.506")
    assert d["comparison_blocked"] is False


def test_cross_direction_partial_fill_leaves_unhedged_side():
    yes_leg = LegQuote(
        "polymarket", "YES",
        asks=[AskLevel(Decimal("0.40"), Decimal("40"))],
        fee_rate=Decimal("0"),
    )
    no_leg = LegQuote(
        "kalshi", "NO",
        asks=[AskLevel(Decimal("0.50"), Decimal("100"))],
        fee_rate=Decimal("0"),
    )
    d = cross_direction(yes_leg, no_leg, 100, match_verified=True)
    assert d["yes"]["filled"] == Decimal("40")
    assert d["no"]["filled"] == Decimal("100")
    assert d["hedged_size"] == Decimal("40")
    assert d["unhedged_yes"] == Decimal("0")
    assert d["unhedged_no"] == Decimal("60")
    assert d["total_cost"] == Decimal("66.00")
    assert d["worst_payout"] == Decimal("40")
    assert d["worst_profit"] == Decimal("-26.00")
    assert d["best_payout"] == Decimal("100")


def test_cross_direction_blocks_unknown_fee_and_unverified_match():
    yes_leg = LegQuote("polymarket", "YES", [AskLevel(Decimal("0.43"), Decimal("1000"))], None)
    no_leg = LegQuote("kalshi", "NO", [AskLevel(Decimal("0.50"), Decimal("1000"))], Decimal("0"))
    d = cross_direction(yes_leg, no_leg, 100, match_verified=True)
    assert d["comparison_blocked"] is True
    assert d["explicit_edge"] is None
    assert any("unknown fee" in b for b in d["blockers"])

    d2 = cross_direction(
        LegQuote("polymarket", "YES", [AskLevel(Decimal("0.43"), Decimal("1000"))], Decimal("0")),
        LegQuote("kalshi", "NO", [AskLevel(Decimal("0.50"), Decimal("1000"))], Decimal("0")),
        100, match_verified=False, blockers=["rules_b: kalshi: status=RULES_PARSED"],
    )
    assert d2["comparison_blocked"] is True
    assert d2["explicit_edge"] is None
    assert d2["worst_payout"] == Decimal("0")
    assert d2["worst_profit"] == -d2["total_cost"]


def test_cross_venue_scan_blocks_unsynchronized_quotes():
    verdict = match_venues(DEMO_CROSS_MARKET_A, DEMO_CROSS_MARKET_B)
    kwargs = dict(
        a_yes_asks=[AskLevel(Decimal("0.43"), Decimal("1000"))],
        a_no_asks=[AskLevel(Decimal("0.58"), Decimal("1000"))],
        b_yes_asks=[AskLevel(Decimal("0.51"), Decimal("1000"))],
        b_no_asks=[AskLevel(Decimal("0.50"), Decimal("1000"))],
        a_fee_rate=Decimal("0"),
        b_fee_rate=Decimal("0"),
        size=100,
        match_verdict=verdict,
    )
    ok = cross_venue_scan("polymarket", "kalshi", quote_skew_seconds=0.5, tolerance_seconds=1.0, **kwargs)
    assert ok["comparison_blocked"] is False
    assert ok["directions"]["a_yes_b_no"]["explicit_edge"] == Decimal("7.00")

    bad = cross_venue_scan("polymarket", "kalshi", quote_skew_seconds=5.0, tolerance_seconds=1.0, **kwargs)
    assert bad["match_verified"] is False
    assert bad["comparison_blocked"] is True
    assert any("not synchronized" in b for b in bad["blockers"])


def test_venue_inventory_and_availability_synthetic_db():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE events (event_id TEXT, venue TEXT)")
    conn.execute("INSERT INTO events VALUES ('p1', 'polymarket')")
    inv = venue_inventory(conn)
    assert inv["venues"] == {"polymarket": 1}
    assert inv["kalshi_present"] is False
    avail = cross_venue_availability(conn)
    assert avail["available"] is False
    assert avail["missing_venues"] == ["kalshi"]
    assert "Kalshi" in avail["reason"]

    conn.execute("INSERT INTO events VALUES ('k1', 'kalshi')")
    avail2 = cross_venue_availability(conn)
    assert avail2["available"] is True
    assert avail2["missing_venues"] == []


@pytest.mark.skipif(not DB.exists(), reason="data/predix.db недоступна")
def test_real_db_readonly_scan_blocked_and_no_kalshi():
    conn = open_readonly(DB)
    try:
        inv = venue_inventory(conn)
        assert inv["polymarket_present"] is True
        assert inv["kalshi_present"] is False
        avail = cross_venue_availability(conn)
        assert avail["available"] is False
        assert "kalshi" in " ".join(avail["missing_venues"]).lower()

        # Реальное событие читается, но правила RULES_PARSED → сравнение заблокировано.
        res = load_real_scan(conn, "polymarket:1595649", sizes=(5, 100))
        assert res["confirmed"] is False
        assert res["rules_status"] != "RULES_VERIFIED"
        assert any("not verified" in b for b in res["validation"].blockers)
        assert res["latency_profile"]

        market = market_from_db(conn, "polymarket:1595649")
        assert market is not None
        assert market.venue == "polymarket"
        assert market.rules_status == "RULES_PARSED"
        assert len(market.outcomes) == 11
    finally:
        conn.close()
