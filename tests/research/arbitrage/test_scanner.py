"""Тесты сканера стоимости полного набора исходов (06 «Arbitrage»)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from predix.research.arbitrage.core import (
    AskLevel,
    OutcomeBook,
    OutcomeSpec,
    scan_set,
    validate_set,
)
from predix.research.arbitrage.demo import (
    DEMO_BOOKS,
    DEMO_SPECS,
    DEMO_RULES_STATUS,
    demo_scan,
)


def make_specs(*bounds_sets, fee_rate="0", min_size="5"):
    specs = []
    for i, (lo, hi, lo_inc, hi_inc) in enumerate(bounds_sets):
        specs.append(OutcomeSpec(
            outcome_id=f"O{i+1}",
            label=f"O{i+1}",
            lower=Decimal(lo) if lo is not None else None,
            upper=Decimal(hi) if hi is not None else None,
            lower_inclusive=lo_inc,
            upper_inclusive=hi_inc,
            unit="F",
            sort_order=i + 1,
            token_yes=f"tok-{i+1}",
            min_order_size=Decimal(min_size) if min_size is not None else None,
            tick_size=Decimal("0.001"),
            fee_rate=Decimal(fee_rate),
            fees_enabled=False,
        ))
    return specs


def make_book(outcome_id, asks, ts, kind="full", best_ask=None, closed=False, acc_orders=True):
    levels = [AskLevel(Decimal(p), Decimal(s)) for p, s in asks]
    levels.sort(key=lambda lv: lv.price)
    best = best_ask if best_ask is not None else (levels[0].price if levels else None)
    return OutcomeBook(
        outcome_id=outcome_id,
        token_id=f"tok-{outcome_id}",
        asks=levels,
        best_ask=best,
        fetched_at=ts,
        source_ts="src-1",
        book_hash="hash-1",
        snapshot_kind=kind,
        best_bid=None,
        closed=closed,
        accepting_orders=acc_orders,
    )


def two_outcome_specs(fee_rate="0", min_size="5"):
    return make_specs(
        (None, "0", False, True),
        ("0", None, False, False),
        fee_rate=fee_rate,
        min_size=min_size,
    )


def two_outcome_books(kind="full", t0=None):
    ts = t0 or datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    return {
        "O1": make_book("O1", [("0.4", "100")], ts, kind=kind),
        "O2": make_book("O2", [("0.4", "100")], ts, kind=kind),
    }


# ----------------------------------------------------------------------
# Базовый демонстрационный пример (0,98 → 1,03)

def test_demo_best_sum_and_depth_cost():
    result = demo_scan((5, 10, 100))
    q100 = next(s for s in result["sizes"] if s.size == 100)
    # сумма верхних цен 0,30 + 0,35 + 0,33 = 0,98 на лот → 98,00 на 100 лотов
    assert q100.best_sum_pre_fee == Decimal("98.00")
    assert q100.total_cost == Decimal("103.00")
    # на 1 лот: 1,03
    assert q100.total_cost / q100.size == Decimal("1.03")
    assert q100.gap_vs_best_pre_fee == Decimal("5.00")


def test_demo_confirmed_matrix_and_payout():
    result = demo_scan((5, 10, 100))
    assert result["confirmed"] is True
    q100 = next(s for s in result["sizes"] if s.size == 100)
    # выплата 100,00, разница -3,00
    assert q100.confirmed_payout == Decimal("100")
    assert q100.confirmed_payout - q100.total_cost == Decimal("-3.00")
    # явная разница не есть прибыль
    assert q100.confirmed_payout - q100.total_cost < 0


def test_demo_void_scenario_loss():
    result = demo_scan((100,))
    sr = result["sizes"][0]
    assert sr.void_loss == sr.total_cost  # выплата 0 при отмене
    assert sr.void_loss > 0


# ----------------------------------------------------------------------
# Сценарии блокировки

def test_missing_outcome_is_blocker():
    specs = DEMO_SPECS
    books = {k: v for k, v in DEMO_BOOKS.items() if k != "B"}  # нет B
    v = validate_set(specs, books, rules_status=DEMO_RULES_STATUS)
    assert v.confirmed is False
    assert "missing outcomes" in "; ".join(v.blockers)
    assert "B" in v.missing_expected


def test_overlapping_ranges_are_blocked():
    # Пересекающиеся диапазоны (A ≤59, B 58-59, C ≥60) — пересечение в 58-59.
    specs = make_specs(
        (None, "59", False, True),
        ("58", "59", True, True),
        ("60", None, True, False),
    )
    t0 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    books = {s.outcome_id: make_book(s.outcome_id, [("0.5", "10")], t0) for s in specs}
    v = validate_set(specs, books, rules_status=DEMO_RULES_STATUS)
    assert v.partition_ok is False
    assert any("overlap" in s for s in v.partition_issues)
    assert v.confirmed is False


def test_insufficient_depth_reports_unfilled():
    specs = make_specs(
        (None, "0", False, True),
        ("1", "2", True, True),
        ("3", None, True, False),
    )
    t0 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    books = {
        "O1": make_book("O1", [("0.3", "10")], t0),   # глубина 10, нужны 100
        "O2": make_book("O2", [("0.4", "100")], t0),
        "O3": make_book("O3", [("0.3", "100")], t0),
    }
    result = scan_set(specs, books, [100], rules_status=DEMO_RULES_STATUS)
    sr = result["sizes"][0]
    o1 = next(p for p in sr.per_outcome if p.outcome_id == "O1")
    assert o1.filled == Decimal("10")
    assert o1.unfilled == Decimal("90")
    assert sr.unfilled_total == Decimal("90")
    assert sr.fully_filled is False
    assert sr.partial_payout_worst == Decimal("10")


def test_async_snapshots_are_blocked():
    specs = make_specs(
        (None, "0", False, True),
        ("1", "2", True, True),
        ("3", None, True, False),
    )
    t0 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    books = {
        "O1": make_book("O1", [("0.3", "100")], t0),
        "O2": make_book("O2", [("0.3", "100")], t0 + timedelta(seconds=5)),
        "O3": make_book("O3", [("0.3", "100")], t0),
    }
    v = validate_set(specs, books, rules_status=DEMO_RULES_STATUS, tolerance_seconds=1.0)
    assert v.snapshots_sync is False
    assert any("synchronized" in b for b in v.blockers)


def test_unknown_fee_is_blocked():
    specs = make_specs(
        (None, "0", False, True),
        ("1", "2", True, True),
        ("3", None, True, False),
        fee_rate="0.01",
    )
    # намеренно скрываем комиссию у O2
    specs[1] = OutcomeSpec(
        outcome_id="O2", label="O2",
        lower=Decimal("1"), upper=Decimal("2"), lower_inclusive=True, upper_inclusive=True,
        unit="F", sort_order=2, token_yes="tok-O2",
        min_order_size=Decimal("5"), tick_size=Decimal("0.001"),
        fee_rate=None, fees_enabled=None,
    )
    t0 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    books = {s.outcome_id: make_book(s.outcome_id, [("0.4", "100")], t0) for s in specs}
    v = validate_set(specs, books, rules_status=DEMO_RULES_STATUS)
    assert v.fees_known is False
    assert any("unknown fee" in b for b in v.blockers)
    assert "O2" in v.fees_unknown


def test_min_order_size_skips_outcome():
    specs = make_specs(
        (None, "0", False, True),
        ("1", "2", True, True),
        ("3", None, True, False),
        min_size="10",
    )
    t0 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    books = {s.outcome_id: make_book(s.outcome_id, [("0.4", "100")], t0) for s in specs}
    result = scan_set(specs, books, [5], rules_status=DEMO_RULES_STATUS)
    sr = result["sizes"][0]
    assert sr.any_below_min is True
    assert all(p.below_min_size for p in sr.per_outcome)
    assert sr.filled_total == Decimal("0")


def test_bbo_snapshot_is_blocked():
    specs = two_outcome_specs()
    books = two_outcome_books(kind="bbo")
    v = validate_set(specs, books, rules_status=DEMO_RULES_STATUS)
    assert v.snapshot_kinds_ok is False
    assert any("full" in b for b in v.blockers)


def test_rules_not_verified_blocks_payout_comparison():
    specs = two_outcome_specs()
    books = two_outcome_books()
    result = scan_set(specs, books, [5], rules_status="RULES_PARSED")
    assert result["confirmed"] is False
    v = result["validation"]
    assert v.profile_is_rules_verified is False
    assert any("not verified" in b for b in v.blockers)


def test_closed_outcome_is_blocked():
    specs = two_outcome_specs()
    t0 = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    books = two_outcome_books(t0=t0)
    books["O1"] = make_book("O1", [("0.5", "100")], t0, closed=True)
    v = validate_set(specs, books, rules_status=DEMO_RULES_STATUS)
    assert any("closed" in b for b in v.blockers)


def test_payout_comparison_only_when_confirmed():
    specs = two_outcome_specs()
    books = two_outcome_books()
    ok = scan_set(specs, books, [5], rules_status="RULES_VERIFIED")
    assert ok["confirmed"] is True
    not_ok = scan_set(specs, books, [5], rules_status="RULES_PARSED")
    assert not_ok["confirmed"] is False
