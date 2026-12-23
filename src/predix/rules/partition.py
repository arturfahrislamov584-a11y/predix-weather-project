from __future__ import annotations

import math
from decimal import Decimal
from fractions import Fraction

from ..domain.models import Outcome


def _lower_key(outcome: Outcome) -> tuple[int, Fraction]:
    if outcome.lower is None:
        return (0, Fraction(0))
    return (1, Fraction(outcome.lower))


def _scaled_bounds(outcome: Outcome, precision: int) -> tuple[int | None, int | None]:
    """Интервал допустимых значений на целочисленной сетке шага 10**-precision.

    Возвращает (нижний индекс, верхний индекс); None означает открытый край.
    """
    scale = 10**precision

    lower_k: int | None = None
    if outcome.lower is not None:
        low = Fraction(outcome.lower) * scale
        if outcome.lower_inclusive:
            lower_k = math.ceil(low)
        else:
            lower_k = math.floor(low) + 1

    upper_k: int | None = None
    if outcome.upper is not None:
        high = Fraction(outcome.upper) * scale
        if outcome.upper_inclusive:
            upper_k = math.floor(high)
        else:
            upper_k = math.ceil(high) - 1

    return lower_k, upper_k


def check_partition(outcomes: list[Outcome], precision: int = 0) -> list[str]:
    """Проверяет, что диапазоны образуют полное разбиение сетки значений профиля.

    Сетка — значения с точностью ``precision`` знаков после запятой. Для
    целочисленного профиля диапазоны ``≤57`` и ``58–59`` стыкуются без пробела.
    Возвращает список проблем; пустой список — разбиение корректно.
    Пробелы, перекрытия и закрытые крайние границы блокируют решение.
    """
    issues: list[str] = []
    if not outcomes:
        return ["no outcomes defined"]
    if precision < 0:
        issues.append(f"invalid precision: {precision}")
        return issues

    ids = [o.outcome_id for o in outcomes]
    if len(ids) != len(set(ids)):
        issues.append("duplicate outcome_id values")

    orders = [o.sort_order for o in outcomes]
    if len(orders) != len(set(orders)):
        issues.append("duplicate sort_order values")

    ordered = sorted(outcomes, key=_lower_key)
    intervals: list[tuple[Outcome, int | None, int | None]] = []
    for o in ordered:
        lower_k, upper_k = _scaled_bounds(o, precision)
        if lower_k is not None and upper_k is not None and lower_k > upper_k:
            issues.append(f"{o.outcome_id}: range contains no values at precision {precision}")
        intervals.append((o, lower_k, upper_k))
        if o.lower is not None and o.upper is not None and Fraction(o.lower) >= Fraction(o.upper):
            issues.append(f"{o.outcome_id}: lower bound is not less than upper bound")

    first_o, first_lo, _ = intervals[0]
    if first_lo is not None:
        issues.append(
            f"partition is closed on the low side: {first_o.outcome_id} starts at {first_o.lower}"
        )
    last_o, _, last_hi = intervals[-1]
    if last_hi is not None:
        issues.append(
            f"partition is closed on the high side: {last_o.outcome_id} ends at {last_o.upper}"
        )

    for (prev, _, prev_hi), (cur, cur_lo, _) in zip(intervals, intervals[1:]):
        if prev_hi is None:
            issues.append(f"overlap: {prev.outcome_id} has no upper bound before {cur.outcome_id}")
            continue
        if cur_lo is None:
            issues.append(f"overlap: {cur.outcome_id} has no lower bound after {prev.outcome_id}")
            continue
        same_bound = (
            prev.upper is not None
            and cur.lower is not None
            and Fraction(prev.upper) == Fraction(cur.lower)
        )
        if prev_hi >= cur_lo:
            if same_bound and prev.upper_inclusive and cur.lower_inclusive:
                issues.append(
                    f"overlap at boundary {prev.upper}: point belongs to both "
                    f"{prev.outcome_id} and {cur.outcome_id}"
                )
            else:
                issues.append(
                    f"overlap between {prev.outcome_id} (upper={prev.upper}, inclusive={prev.upper_inclusive}) "
                    f"and {cur.outcome_id} (lower={cur.lower}, inclusive={cur.lower_inclusive})"
                )
        elif cur_lo != prev_hi + 1:
            if same_bound and not prev.upper_inclusive and not cur.lower_inclusive:
                issues.append(
                    f"gap at boundary {prev.upper}: point belongs to neither "
                    f"{prev.outcome_id} nor {cur.outcome_id}"
                )
            else:
                issues.append(
                    f"gap between {prev.outcome_id} (upper={prev.upper}, inclusive={prev.upper_inclusive}) "
                    f"and {cur.outcome_id} (lower={cur.lower}, inclusive={cur.lower_inclusive})"
                )

    prev_order = ordered[0].sort_order
    for o in ordered[1:]:
        if o.sort_order < prev_order:
            issues.append("sort_order does not follow range order")
            break
        prev_order = o.sort_order

    return issues
