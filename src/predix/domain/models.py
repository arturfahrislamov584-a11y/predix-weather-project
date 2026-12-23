from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .enums import ProfileValidation, RuleStatus
from .units import normalize_unit


class Outcome(BaseModel):
    """Диапазон исходов одного события (бинарный рынок на каждый диапазон)."""

    model_config = ConfigDict(frozen=True)

    outcome_id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    lower: Decimal | None = None
    upper: Decimal | None = None
    lower_inclusive: bool = False
    upper_inclusive: bool = False
    unit: str
    sort_order: int

    @field_validator("unit")
    @classmethod
    def _unit(cls, value: str) -> str:
        return normalize_unit(value)

    @model_validator(mode="after")
    def _bounds(self) -> "Outcome":
        if self.lower is None and self.upper is None:
            raise ValueError("outcome must be bounded on at least one side")
        if self.lower is None and self.lower_inclusive:
            raise ValueError("open lower edge cannot be inclusive")
        if self.upper is None and self.upper_inclusive:
            raise ValueError("open upper edge cannot be inclusive")
        if self.lower is not None and self.upper is not None and self.lower >= self.upper:
            raise ValueError(f"lower bound must be < upper bound: {self.lower} >= {self.upper}")
        return self

    def contains(self, value: Fraction) -> bool:
        if self.lower is not None:
            lo = Fraction(self.lower)
            if value < lo or (value == lo and not self.lower_inclusive):
                return False
        if self.upper is not None:
            hi = Fraction(self.upper)
            if value > hi or (value == hi and not self.upper_inclusive):
                return False
        return True


class ResolutionProfile(BaseModel):
    """Версия профиля расчёта: правила перевода итогового значения в диапазон."""

    model_config = ConfigDict(frozen=True)

    profile_id: str = Field(min_length=1)
    version: int = Field(ge=1)
    station_id: str = Field(min_length=1)
    product: str = Field(min_length=1)
    unit: str
    precision: int = Field(ge=0, le=6)
    rounding: Literal["half_up", "half_even", "floor", "ceil"] | None = None
    aggregation: Literal["max", "min"] = "max"
    day_boundary: Literal["local_midnight"] = "local_midnight"
    outcomes: list[Outcome] = Field(min_length=1)
    rules_url: str | None = None
    rules_text: str | None = None
    rules_text_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    rules_received_at: datetime | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    status: RuleStatus = RuleStatus.DISCOVERED
    label_validation: ProfileValidation = ProfileValidation.UNVALIDATED
    verified_by: str | None = None

    @field_validator("unit")
    @classmethod
    def _unit(cls, value: str) -> str:
        return normalize_unit(value)

    @model_validator(mode="after")
    def _consistency(self) -> "ResolutionProfile":
        bad_units = {o.unit for o in self.outcomes if o.unit != self.unit}
        if bad_units:
            raise ValueError(f"outcome units {sorted(bad_units)} do not match profile unit {self.unit}")
        return self

    @property
    def is_decision_ready(self) -> bool:
        return self.status == RuleStatus.RULES_VERIFIED


class Station(BaseModel):
    """Метеостанция, к которой привязаны события."""

    model_config = ConfigDict(frozen=True)

    station_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    external_ids: dict[str, str] = Field(default_factory=dict)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    elevation_m: float | None = None
    timezone: str
    active_from: date | None = None
    active_to: date | None = None

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown IANA timezone: {value!r}") from exc
        return value
