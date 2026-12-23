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


def evaluate_buy_no(
    size,
    probability_no,
    no_asks: list[dict],
    *,
    fee_rate=Decimal(0),
    limit_price=None,
    allow_partial: bool = True,
    fee_override=None,
) -> dict:
    """Оценка покупки NO-токена диапазона (раздел 8.1 ТЗ: дополнение вероятности).

    Бинарная выплата $1, если диапазон НЕ выиграл; ``probability_no`` = 1 − p(диапазона);
    цена берётся из книги NO-токена соответствующего диапазона. Механика книги та же,
    что у ``evaluate_buy_yes``.
    """
    return evaluate_buy_yes(
        size,
        probability_no,
        no_asks,
        fee_rate=fee_rate,
        limit_price=limit_price,
        allow_partial=allow_partial,
        fee_override=fee_override,
    )


def evaluate_portfolio(
    positions: list[dict],
    outcome_probabilities: dict[str, Decimal | float],
    *,
    payout=Decimal(1),
) -> dict:
    """Сценарная оценка портфеля позиций YES/NO по всем исходам события (раздел 8.1).

    positions: [{outcome_id, size, cost, side?}] где cost — полная стоимость позиции,
    side — 'YES' (по умолчанию) или 'NO'. YES платит, если выиграл его диапазон;
    NO по диапазону платит, если диапазон НЕ выиграл.
    outcome_probabilities: {outcome_id: вероятность} по полному набору исходов.
    """
    payout_d = Decimal(str(payout))
    total_cost = sum(
        (Decimal(str(p["cost"])) for p in positions), Decimal(0)
    )

    scenarios = []
    for outcome_id, prob in outcome_probabilities.items():
        payout_s = Decimal(0)
        for p in positions:
            side = str(p.get("side") or "YES").upper()
            size = Decimal(str(p["size"]))
            if side == "NO":
                if outcome_id != p["outcome_id"]:
                    payout_s += size * payout_d
            else:
                if outcome_id == p["outcome_id"]:
                    payout_s += size * payout_d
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
