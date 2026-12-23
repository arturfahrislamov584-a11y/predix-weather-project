from __future__ import annotations

import math
from decimal import Decimal


def taker_fee(shares: Decimal, price: Decimal, rate: Decimal) -> Decimal:
    """Комиссия тейкера: C × rate × p × (1 − p) (feeSchedule.rate погодных рынков).

    При rate = 0 комиссия не взимается. Округление — до 6 знаков после запятой.
    """
    if rate <= 0 or shares <= 0 or price <= 0:
        return Decimal(0)
    fee = shares * rate * price * (Decimal(1) - price)
    return fee.quantize(Decimal("0.000001"))


def validate_probabilities(probabilities: list[float], tol: float = 1e-8) -> list[str]:
    """Проверки распределения (раздел 6.2 ТЗ): конечные числа, [0,1], сумма 1."""
    issues: list[str] = []
    if not probabilities:
        return ["distribution is empty"]
    for i, p in enumerate(probabilities):
        if not isinstance(p, (int, float)) or not math.isfinite(p):
            issues.append(f"p[{i}] is not finite: {p!r}")
        elif p < 0 or p > 1:
            issues.append(f"p[{i}]={p} is outside [0, 1]")
    total = sum(p for p in probabilities if isinstance(p, (int, float)) and math.isfinite(p))
    if abs(total - 1.0) > tol:
        issues.append(f"sum of probabilities {total!r} differs from 1 by more than {tol:g}")
    return issues
