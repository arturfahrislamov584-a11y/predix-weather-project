from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import pytest

from predix.domain.units import (
    UnknownUnit,
    convert_temperature,
    normalize_unit,
    to_fraction,
)


def test_normalize_aliases():
    assert normalize_unit("°F") == "F"
    assert normalize_unit("c") == "C"
    assert normalize_unit(" C ") == "C"
    with pytest.raises(UnknownUnit):
        normalize_unit("K")


def test_conversion_is_exact_and_single_step():
    assert convert_temperature(Fraction(32), "F", "C") == Fraction(0)
    assert convert_temperature(Fraction(212), "F", "C") == Fraction(100)
    assert convert_temperature(Fraction(0), "C", "F") == Fraction(32)
    # 58 °F = 14.444... °C — не округляется насильно
    assert convert_temperature(Fraction(58), "F", "C") == Fraction(130, 9)
    assert convert_temperature(Fraction(58), "F", "F") == Fraction(58)
    # 32.9 °F = ровно 0.5 °C
    assert convert_temperature(Fraction(Decimal("32.9")), "F", "C") == Fraction(1, 2)


def test_to_fraction_rejects_non_finite():
    with pytest.raises(ValueError):
        to_fraction(float("nan"))
    with pytest.raises(ValueError):
        to_fraction("inf")
    assert to_fraction("58.4") == Fraction(584, 10)
    assert to_fraction(Decimal("-3")) == Fraction(-3)
