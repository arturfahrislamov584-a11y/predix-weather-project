from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation
from fractions import Fraction

_ALIASES = {
    "F": "F",
    "f": "F",
    "°F": "F",
    "C": "C",
    "c": "C",
    "°C": "C",
}


class UnknownUnit(ValueError):
    """Единица температуры не поддерживается."""


def normalize_unit(unit: str) -> str:
    """Приводит обозначение единицы к каноническому виду ('F' или 'C')."""
    if not isinstance(unit, str):
        raise UnknownUnit(f"unsupported temperature unit: {unit!r}")
    try:
        return _ALIASES[unit.strip()]
    except KeyError as exc:
        raise UnknownUnit(f"unsupported temperature unit: {unit!r}") from exc


def to_fraction(value: int | float | str | Decimal | Fraction) -> Fraction:
    """Точное представление числа без двоичной погрешности float."""
    if isinstance(value, bool):
        raise TypeError("bool is not a temperature value")
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"non-finite value: {value!r}")
        return Fraction(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"non-finite value: {value!r}")
        return Fraction(Decimal(str(value)))
    if isinstance(value, str):
        try:
            dec = Decimal(value.strip())
        except InvalidOperation as exc:
            raise ValueError(f"invalid decimal value: {value!r}") from exc
        if not dec.is_finite():
            raise ValueError(f"non-finite value: {value!r}")
        return Fraction(dec)
    raise TypeError(f"unsupported value type: {type(value).__name__}")


def convert_temperature(value: Fraction, src_unit: str, dst_unit: str) -> Fraction:
    """Однократная точная конвертация температуры между °F и °C."""
    src = normalize_unit(src_unit)
    dst = normalize_unit(dst_unit)
    if src == dst:
        return value
    if src == "C":
        return value * Fraction(9, 5) + 32
    return (value - 32) * Fraction(5, 9)
