"""Тесты частичного заполнения, порядка, комиссий, выхода по бидам и задержки."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from predix.research.arbitrage.core import (
    AskLevel,
    BidLevel,
    OutcomeBook,
    OutcomeSpec,
    books_as_of,
    latency_profile,
    scan_set,
)


def _specs(fee_rate="0.01", min_size="5", extra=3):
    bounds = [
        (None, "0", False, True),
        ("1", "2", True, True),
        ("3", None, True, False),
    ]
    specs = []
    for i in range(extra):
        lo, hi, lo_inc, hi_inc = bounds[i] if i < len(bounds) else (None, None, False, False)
        specs.append(OutcomeSpec(
            outcome_id=f"O{i+1}", label=f"O{i+1}",
            lower=Decimal(lo) if lo is not None else None,
            upper=Decimal(hi) if hi is not None else None,
            lower_inclusive=lo_inc, upper_inclusive=hi_inc,
            unit="F", sort_order=i + 1, token_yes=f"tok-{i+1}",
            min_order_size=Decimal(min_size), tick_size=Decimal("0.001"),
            fee_rate=Decimal(fee_rate), fees_enabled=True,
        ))
    return specs


def _book(outcome_id, asks, ts, bids=None, kind="full"):
    return OutcomeBook(
        outcome_id=outcome_id,
        token_id=f"tok-{outcome_id}",
        asks=[AskLevel(Decimal(p), Decimal(s)) for p, s in asks],
        best_ask=Decimal(asks[0][0]) if asks else None,
        fetched_at=ts,
        source_ts="src-1",
        book_hash="h",
        snapshot_kind=kind,
        best_bid=Decimal(bids[0][0]) if bids else None,
        bids=[BidLevel(Decimal(p), Decimal(s)) for p, s in (bids or [])],
    )


def _two_specs():
    return _specs(extra=2)


def _ts():
    return datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)


def test_level_fills_fees_sum_to_outcome_totals():
    specs = _two_specs()
    t0 = _ts()
    books = {
        "O1": _book("O1", [("0.40", "60"), ("0.50", "100")], t0),
        "O2": _book("O2", [("0.30", "200")], t0),
    }
    result = scan_set(specs, books, [100], rules_status="RULES_VERIFIED")
    sr = result["sizes"][0]
    o1 = next(p for p in sr.per_outcome if p.outcome_id == "O1")
    assert o1.levels_used == 2
    assert [lf.size for lf in o1.level_fills] == [Decimal("60"), Decimal("40")]
    assert sum(lf.cost for lf in o1.level_fills) == o1.cost_pre_fee
    assert sum(lf.fee for lf in o1.level_fills) == o1.fee
    assert o1.fee > 0
    assert o1.total_cost == o1.cost_pre_fee + o1.fee
    assert sr.total_fee == sum(p.fee for p in sr.per_outcome)
    assert sr.total_cost == sr.total_cost_pre_fee + sr.total_fee


def test_partial_fill_worst_best_and_exit_at_bid():
    specs = _two_specs()
    t0 = _ts()
    books = {
        "O1": _book("O1", [("0.30", "10")], t0, bids=[("0.20", "10")]),
        "O2": _book("O2", [("0.30", "100")], t0, bids=[("0.20", "100")]),
    }
    result = scan_set(specs, books, [100], rules_status="RULES_VERIFIED")
    sr = result["sizes"][0]
    o1 = next(p for p in sr.per_outcome if p.outcome_id == "O1")
    assert o1.filled == Decimal("10") and o1.unfilled == Decimal("90")
    assert sr.partial_payout_worst == Decimal("10")
    assert sr.partial_payout_best == Decimal("100")
    assert sr.worst_profit_if_partial == Decimal("10") - sr.total_cost
    assert sr.best_profit_if_partial == Decimal("100") - sr.total_cost
    # Выход по бидам покрывает заполненную часть (10 + 100 лотов).
    assert sr.exit_complete is True
    assert sr.exit_proceeds_total is not None
    assert sr.exit_loss is not None
    assert sr.exit_proceeds_total < sr.total_cost  # выход с убытком


def test_partial_fill_exit_unknown_without_bids():
    specs = _two_specs()
    t0 = _ts()
    books = {
        "O1": _book("O1", [("0.30", "10")], t0),  # бидов нет
        "O2": _book("O2", [("0.30", "100")], t0),
    }
    result = scan_set(specs, books, [100], rules_status="RULES_VERIFIED")
    sr = result["sizes"][0]
    assert sr.exit_complete is False
    assert sr.exit_proceeds_total is None
    assert sr.exit_loss is None


def test_sequential_execution_stops_on_incomplete_leg_and_order_matters():
    specs = _two_specs()
    t0 = _ts()
    books = {
        "O1": _book("O1", [("0.30", "10")], t0),   # мелкая глубина
        "O2": _book("O2", [("0.40", "100")], t0),
    }
    ok = scan_set(specs, books, [100], rules_status="RULES_VERIFIED",
                  execution_order=["O1", "O2"])
    first = ok["sizes"][0].sequential_execution
    assert first["aborted_at"] == "O1"
    assert first["completed_legs"] == 0
    assert first["all_filled"] is False
    assert first["guaranteed_payout"] == Decimal("0")
    assert first["worst_case_net"] == -first["total_cost"]
    # Куплена только часть O1 (10 лотов), O2 не покупался.
    # O1: 10 × 0,30 = 3,00; комиссия 10 × 0,01 × 0,30 × 0,70 = 0,021.
    assert first["executed"] == ["O1"]
    assert first["total_cost"] == Decimal("3.021")

    rev = scan_set(specs, books, [100], rules_status="RULES_VERIFIED",
                   execution_order=["O2", "O1"])
    second = rev["sizes"][0].sequential_execution
    assert second["aborted_at"] == "O1"
    assert second["completed_legs"] == 1
    assert second["executed"] == ["O2", "O1"]
    assert second["total_cost"] > first["total_cost"]
    # O2: 100 × 0,40 = 40,00; комиссия 100 × 0,01 × 0,40 × 0,60 = 0,24.
    assert second["total_cost"] == Decimal("43.261")


def test_sequential_execution_aborts_below_min_size():
    specs = _specs(min_size="10", extra=2)
    t0 = _ts()
    books = {
        "O1": _book("O1", [("0.30", "100")], t0),
        "O2": _book("O2", [("0.30", "100")], t0),
    }
    result = scan_set(specs, books, [5], rules_status="RULES_VERIFIED")
    seq = result["sizes"][0].sequential_execution
    assert seq["all_filled"] is False
    assert seq["aborted_at"] == "O1"
    assert seq["total_cost"] == Decimal("0")
    assert seq["guaranteed_payout"] == Decimal("0")


def _make_snapshot_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE market_snapshots ("
        "snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "event_id TEXT NOT NULL, outcome_id TEXT NOT NULL, token_id TEXT NOT NULL,"
        "side TEXT NOT NULL, fetched_at TEXT NOT NULL, source_ts TEXT, book_hash TEXT,"
        "best_bid TEXT, best_ask TEXT, bids_json TEXT NOT NULL, asks_json TEXT NOT NULL,"
        "snapshot_kind TEXT NOT NULL DEFAULT 'full',"
        "UNIQUE (event_id, token_id, fetched_at))"
    )
    return conn


def _insert_snapshot(conn, event_id, oid, fetched_at, asks, bids=None, kind="full"):
    conn.execute(
        "INSERT INTO market_snapshots (event_id, outcome_id, token_id, side, fetched_at,"
        " source_ts, book_hash, best_bid, best_ask, bids_json, asks_json, snapshot_kind)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            event_id, oid, f"tok-{oid}", "YES", fetched_at, "src", "h",
            None, asks[0]["price"] if asks else None,
            json.dumps(bids or []), json.dumps(asks), kind,
        ),
    )
    conn.commit()


def test_latency_profile_uses_latest_snapshot_per_leg():
    conn = _make_snapshot_db()
    specs = _two_specs()
    t0 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(seconds=300)
    t0s = t0.strftime("%Y-%m-%dT%H:%M:%SZ")
    t1s = t1.strftime("%Y-%m-%dT%H:%M:%SZ")
    _insert_snapshot(conn, "e1", "O1", t0s, [{"price": "0.40", "size": "100"}])
    _insert_snapshot(conn, "e1", "O2", t0s, [{"price": "0.40", "size": "100"}])
    _insert_snapshot(conn, "e1", "O1", t1s, [{"price": "0.50", "size": "100"}])

    profile = latency_profile(conn, "e1", specs, [100], decision_at=t0, delays=(0, 300))
    assert len(profile) == 2
    d0, d300 = profile
    # Комиссии: O1@0,40 = 0,24; O2@0,40 = 0,24; база 80,48.
    # Через 300 с O1@0,50 = 0,25; O2 остаётся на 0,40 (0,24) → 90,49.
    assert d0["per_size"][0]["cost"] == Decimal("80.480000")
    assert d0["per_size"][0]["delta"] == Decimal("0.000000")
    assert d300["per_size"][0]["cost"] == Decimal("90.490000")
    assert d300["per_size"][0]["delta"] == Decimal("10.010000")
    assert d300["newer_snapshots_used"] == ["O1"]
    assert d300["legs"]["O1"]["newer_than_decision"] is True
    assert d300["legs"]["O2"]["newer_than_decision"] is False
    assert d300["legs"]["O2"]["age_seconds"] == 300.0


def test_latency_profile_zero_fee_exact_delta():
    conn = _make_snapshot_db()
    specs = _specs(fee_rate="0", extra=2)
    t0 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(seconds=300)
    t0s = t0.strftime("%Y-%m-%dT%H:%M:%SZ")
    t1s = t1.strftime("%Y-%m-%dT%H:%M:%SZ")
    _insert_snapshot(conn, "e1", "O1", t0s, [{"price": "0.40", "size": "100"}])
    _insert_snapshot(conn, "e1", "O2", t0s, [{"price": "0.40", "size": "100"}])
    _insert_snapshot(conn, "e1", "O1", t1s, [{"price": "0.50", "size": "100"}])

    profile = latency_profile(conn, "e1", specs, [100], decision_at=t0, delays=(0, 300))
    assert profile[0]["per_size"][0]["cost"] == Decimal("80.00")
    assert profile[1]["per_size"][0]["cost"] == Decimal("90.00")
    assert profile[1]["per_size"][0]["delta"] == Decimal("10.00")
    assert profile[1]["per_size"][0]["relative_pct"] == Decimal("12.5")


def test_books_as_of_reports_missing_when_no_snapshot():
    conn = _make_snapshot_db()
    t0 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    t_after = t0 + timedelta(seconds=10)
    _insert_snapshot(conn, "e1", "O1", t_after.strftime("%Y-%m-%dT%H:%M:%SZ"),
                     [{"price": "0.40", "size": "100"}])
    books, meta = books_as_of(conn, "e1", ["O1", "O2"], t0)
    assert books == {}
    assert meta["O1"]["missing"] is True
    assert meta["O2"]["missing"] is True
