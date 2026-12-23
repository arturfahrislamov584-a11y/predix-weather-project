from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from ..domain.models import Outcome, ResolutionProfile
from ..domain.units import convert_temperature, normalize_unit, to_fraction
from .partition import check_partition


class ProfileBlocked(Exception):
    """Профиль не допускает однозначного перевода значения в диапазон."""

    def __init__(self, issues: list[str]):
        self.issues = list(issues)
        super().__init__("; ".join(self.issues))


class MappingError(Exception):
    """Значение не может быть сопоставлено диапазону."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


def _scale(value: Fraction, precision: int) -> Fraction:
    return value * (10**precision)


def _fits_precision(value: Fraction, precision: int) -> bool:
    return _scale(value, precision).denominator == 1


def _apply_rounding(value: Fraction, precision: int, mode: str) -> Fraction:
    """Однократное округление точной дроби до precision знаков."""
    import math

    scaled = _scale(value, precision)
    if mode == "half_even":
        rounded = round(scaled)  # Fraction: точные банковские правила
    elif mode == "floor":
        rounded = math.floor(scaled)
    elif mode == "ceil":
        rounded = math.ceil(scaled)
    elif mode == "half_up":
        if scaled >= 0:
            rounded = math.floor(scaled + Fraction(1, 2))
        else:
            rounded = -math.floor(-scaled + Fraction(1, 2))
    else:  # pragma: no cover - Literal в модели не пропустит другое значение
        raise ValueError(f"unknown rounding mode: {mode}")
    return Fraction(rounded, 10**precision)


def map_value_to_outcome(
    value: int | float | str | Decimal,
    profile: ResolutionProfile,
    *,
    unit: str | None = None,
) -> Outcome:
    """Переводит итоговое значение в ровно один диапазон профиля.

    Конвертация единиц выполняется один раз и точно. Если значение не
    помещается в объявленную точность профиля, округление применяется только
    при явно заданном режиме ``profile.rounding``; иначе — ошибка.
    """
    issues = check_partition(profile.outcomes, profile.precision)
    if issues:
        raise ProfileBlocked(issues)

    try:
        raw = to_fraction(value)
    except (TypeError, ValueError) as exc:
        raise MappingError("VALUE_INVALID", str(exc)) from exc

    source_unit = normalize_unit(unit) if unit is not None else profile.unit
    converted = convert_temperature(raw, source_unit, profile.unit)

    if not _fits_precision(converted, profile.precision):
        if profile.rounding is None:
            raise MappingError(
                "VALUE_PRECISION_MISMATCH",
                f"value {converted} does not fit precision {profile.precision} "
                f"{profile.unit} and no rounding rule is declared",
            )
        converted = _apply_rounding(converted, profile.precision, profile.rounding)

    matches = [o for o in profile.outcomes if o.contains(converted)]
    if not matches:
        raise MappingError("OUTCOME_NOT_FOUND", f"value {converted} {profile.unit} is not covered")
    if len(matches) > 1:
        raise MappingError(
            "OUTCOME_AMBIGUOUS",
            "value matches several outcomes: " + ", ".join(o.outcome_id for o in matches),
        )
    return matches[0]
