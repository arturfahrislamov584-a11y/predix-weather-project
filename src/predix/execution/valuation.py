from __future__ import annotations

from decimal import Decimal

from ..audit.polymarket import buy_cost
from .costs import taker_fee


def _dec(value) -> Decimal | None:
    if value is None:
        return None
    return value if isinstance(value, Decimal) else Decimal(str(value))


def evaluate_buy_yes(
    size,
    probability,
    asks: list[dict],
    *,
    fee_rate=Decimal(0),
    limit_price=None,
    allow_partial: bool = True,
    fee_override=None,
) -> dict:
    """Оценка покупки YES по уровням ask (раздел 8.1 ТЗ).

    Возвращает исполненное количество, стоимость без расходов, комиссию, полную
    стоимость, VWAP, EV, край (probability − VWAP), худший убыток.
    """
    size_d = Decimal(str(size))
    prob = Decimal(str(probability))
    fee_rate_d = Decimal(str(fee_rate or 0))
    limit_d = _dec(limit_price) if limit_price is not None else None

    res = buy_cost(asks, size_d, limit_d)
    filled = res["filled"]
    cost = res["cost"]
    vwap = res["vwap"]
    levels = res["levels"]
    unfilled = res["unfilled"]

    if not allow_partial and unfilled > 0:
        filled = Decimal(0)
        cost = Decimal(0)
        vwap = None
        levels = []
        unfilled = size_d
        res = {**res, "filled": filled, "cost": cost, "vwap": vwap, "levels": levels, "unfilled": unfilled}

    if fee_override is not None:
        fee = Decimal(str(fee_override))
    else:
        fee = sum((taker_fee(take, price, fee_rate_d) for price, take in levels), Decimal(0))
    total_cost = cost + fee
    ev = filled * prob - total_cost if filled > 0 else Decimal(0)
    edge = (prob - vwap) if vwap is not None else None
    return {
        "filled": filled,
        "unfilled": unfilled,
        "full_fill": filled == size_d,
        "cost": cost,
        "fee": fee,
        "total_cost": total_cost,
        "vwap": vwap,
        "ev": ev,
        "edge": edge,
        "ev_per_capital": (ev / total_cost) if total_cost > 0 else None,
        "worst_loss": total_cost if filled > 0 else Decimal(0),
        "levels": levels,
    }


def evaluate_portfolio(
    positions: list[dict],
    outcome_probabilities: dict[str, Decimal | float],
    *,
    payout=Decimal(1),
) -> dict:
    """Сценарная оценка портфеля YES-позиций по всем исходам события (раздел 8.1).

    positions: [{outcome_id, size, cost}] где cost — полная стоимость позиции.
    outcome_probabilities: {outcome_id: вероятность} по полному набору исходов.
    """
    payout_d = Decimal(str(payout))
    total_cost = sum(
        (Decimal(str(p["cost"])) for p in positions), Decimal(0)
    )
    size_by_outcome: dict[str, Decimal] = {}
    for p in positions:
        oid = p["outcome_id"]
        size_by_outcome[oid] = size_by_outcome.get(oid, Decimal(0)) + Decimal(str(p["size"]))

    scenarios = []
    for outcome_id, prob in outcome_probabilities.items():
        payout_s = size_by_outcome.get(outcome_id, Decimal(0)) * payout_d
        prob_d = Decimal(str(prob))
        scenarios.append(
            {
                "outcome_id": outcome_id,
                "prob": prob_d,
                "payout": payout_s,
                "profit": payout_s - total_cost,
            }
        )
    ev = sum((s["prob"] * s["profit"] for s in scenarios), Decimal(0))
    worst_profit = min((s["profit"] for s in scenarios), default=Decimal(0))
    worst_loss = max(Decimal(0), -worst_profit)
    return {
        "scenarios": scenarios,
        "total_cost": total_cost,
        "ev": ev,
        "worst_profit": worst_profit,
        "worst_loss": worst_loss,
    }
