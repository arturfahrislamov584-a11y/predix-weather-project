from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from predix.execution.costs import taker_fee, validate_probabilities
from predix.execution.valuation import evaluate_buy_yes, evaluate_portfolio
from predix.storage.registry import Registry

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO_ROOT / "migrations" / "sqlite"


def asks(*levels):
    return [{"price": Decimal(p), "size": Decimal(s)} for p, s in levels]


def test_t06_buy_yes_with_commission():
    # T06: 10 YES, 4 по $0.20 и 6 по $0.25, комиссия $0.02, вероятность 0.30
    val = evaluate_buy_yes(
        Decimal(10), Decimal("0.30"), asks(("0.20", "4"), ("0.25", "6")),
        fee_rate=Decimal(0), fee_override=Decimal("0.02"),
    )
    assert val["filled"] == Decimal(10)
    assert val["cost"] == Decimal("2.30")
    assert val["vwap"] == Decimal("0.23")
    assert val["total_cost"] == Decimal("2.32")
    assert val["ev"] == Decimal("0.68")


def test_t07_level_disappeared_limit_and_partial():
    # вторая ступень исчезла; лимит $0.25 → доступно только 4 шт по $0.20
    book = asks(("0.20", "4"), ("0.30", "6"))
    partial = evaluate_buy_yes(
        Decimal(10), Decimal("0.5"), book, limit_price=Decimal("0.25"), allow_partial=True
    )
    assert partial["filled"] == Decimal(4)
    assert partial["cost"] == Decimal("0.80")
    assert partial["unfilled"] == Decimal(6)
    # при условии только полного исполнения — 0
    full_only = evaluate_buy_yes(
        Decimal(10), Decimal("0.5"), book, limit_price=Decimal("0.25"), allow_partial=False
    )
    assert full_only["filled"] == Decimal(0)
    assert full_only["ev"] == Decimal(0)


def test_t08_portfolio_two_yes_ranges():
    # T08: два YES разных диапазонов по $0.29 и $0.18, вероятности 0.48 и 0.25
    portfolio = evaluate_portfolio(
        [
            {"outcome_id": "a", "size": 1, "cost": Decimal("0.29")},
            {"outcome_id": "b", "size": 1, "cost": Decimal("0.18")},
        ],
        {"a": Decimal("0.48"), "b": Decimal("0.25"), "other": Decimal("0.27")},
    )
    assert portfolio["total_cost"] == Decimal("0.47")
    assert portfolio["ev"] == Decimal("0.26")
    assert portfolio["worst_loss"] == Decimal("0.47")
    profits = {s["outcome_id"]: s["profit"] for s in portfolio["scenarios"]}
    assert profits["a"] == Decimal("0.53")
    assert profits["b"] == Decimal("0.53")
    assert profits["other"] == Decimal("-0.47")


def test_t05_probability_validation():
    assert validate_probabilities([0.2, 0.5, 0.3]) == []
    assert validate_probabilities([-0.1, 0.6, 0.5])  # отрицательная и сумма
    assert validate_probabilities([0.2, 0.2])  # сумма != 1
    assert validate_probabilities([float("nan"), 0.5, 0.5])
    assert validate_probabilities([0.6, 0.6, 0.0])


def test_taker_fee_formula():
    # 10 шт по 0.5 при rate 0.01 → 10 * 0.01 * 0.5 * 0.5 = 0.025
    assert taker_fee(Decimal(10), Decimal("0.5"), Decimal("0.01")) == Decimal("0.025")
    assert taker_fee(Decimal(10), Decimal("0.5"), Decimal(0)) == Decimal(0)


def test_decisions_immutable_and_ledger(tmp_path: Path):
    reg = Registry(tmp_path / "predix.db", migrations_dir=MIGRATIONS)
    rec = {
        "decision_id": "polymarket:1|edge|2026-12-23T12:00:00Z",
        "event_id": "polymarket:1",
        "decision_at": "2026-12-23T12:00:00Z",
        "strategy_id": "edge",
        "status": "NO_TRADE",
        "reasons_json": '["NO_EDGE"]',
    }
    assert reg.save_decision(rec) is True
    rec2 = dict(rec, status="PAPER_ORDER")
    assert reg.save_decision(rec2) is False
    assert reg.get_decision(rec["decision_id"])["status"] == "NO_TRADE"

    reg.add_ledger_entry("DEPOSIT", Decimal(500), note="initial")
    bal = reg.add_ledger_entry("BUY", Decimal("-25.3"), order_id="ord-1", event_id="polymarket:1")
    assert bal == Decimal("474.7")
    assert reg.ledger_balance() == Decimal("474.7")
    assert reg.counts()["decisions"] == 1
    reg.close()
