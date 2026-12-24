"""Схема релиза и сеанса для направления 05 «Box Office».

Релиз — завершённый или ожидающий завершения фильм. Сеанс — конкретный показ
в зале с учётом проданных, свободных, заблокированных и неизвестных мест.

Все времена храним в местном часе кинотеатра с IANA-зоной. Сеанс не должен
требовать загрузки базы данных: контракт намеренно независим от data/predix.db.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_CAPACITY = 10_000


class ReleaseInfo(BaseModel):
    """Релиз фильма с официальной сводкой (агрегат, а не детали продаж)."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    release_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    territory: str = Field(min_length=2, max_length=16)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    wide_date: date
    timezone: str
    expected_sessions: int | None = Field(default=None, ge=1)
    official_first_weekend_gross: Decimal | None = Field(default=None, ge=0)
    official_total_gross: Decimal | None = Field(default=None, ge=0)
    official_source_url: str | None = None
    official_checked_at: date | None = None
    evidence: Literal["official_aggregate", "studio_estimate", "unverified"] = "unverified"
    notes: str = ""

    @field_validator("timezone")
    @classmethod
    def _tz(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown IANA timezone: {value!r}") from exc
        return value

    @model_validator(mode="after")
    def _gross_consistency(self) -> "ReleaseInfo":
        if (
            self.official_first_weekend_gross is not None
            and self.official_total_gross is not None
            and self.official_first_weekend_gross > self.official_total_gross
        ):
            raise ValueError(
                "first-weekend gross cannot exceed the official total: "
                f"{self.official_first_weekend_gross} > {self.official_total_gross}"
            )
        return self


class Session(BaseModel):
    """Один сеанс фильма: зрительские места разделены по статусу.

    Проданные (sold), заблокированные (blocked, например залами вне свободного
    продажи) и неизвестные (unknown) места отделены от свободных. Свободные
    места вычисляются, поэтому сумма статусных мест не может превышать вместимость.
    """

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    session_id: str = Field(min_length=1)
    release_id: str = Field(min_length=1)
    theater_id: str = Field(min_length=1)
    starts_local: datetime
    capacity: int = Field(ge=1, le=MAX_CAPACITY)
    sold: int = Field(ge=0)
    blocked: int = Field(ge=0)
    unknown: int = Field(ge=0)

    @field_validator("starts_local")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("session time must be timezone-aware")
        return value

    @model_validator(mode="after")
    def _seats_fit(self) -> "Session":
        accounted = self.sold + self.blocked + self.unknown
        if accounted > self.capacity:
            raise ValueError(
                f"sold+blocked+unknown ({accounted}) exceeds capacity ({self.capacity})"
            )
        return self

    @property
    def free(self) -> int:
        return self.capacity - self.sold - self.blocked - self.unknown

    def service_date(self, tz_name: str) -> date:
        """Дата обслуживания в зоне кинотеатра, а не UTC."""
        return self.starts_local.astimezone(ZoneInfo(tz_name)).date()


def local_service_time(dt: datetime, tz_name: str) -> datetime:
    """Сдвиг времени на местную зону: UTC-сдвиг меняет дату обслуживания."""
    return dt.astimezone(ZoneInfo(tz_name))


def gross_range(
    sessions,
    min_price: Decimal | float | int,
    max_price: Decimal | float | int,
    currency: str,
    label: str = "first weekend",
) -> "GrossRange":
    """Интервал сборов по проданным местам: от min до max цены, границы включены."""
    lo = Decimal(str(min_price))
    hi = Decimal(str(max_price))
    if lo < 0:
        raise ValueError("min price cannot be negative")
    if hi < lo:
        raise ValueError(f"max price ({hi}) cannot be below min price ({lo})")
    sold = sum(s.sold for s in sessions)
    return GrossRange(
        low=Decimal(sold) * lo,
        high=Decimal(sold) * hi,
        currency=currency,
        label=label,
        sold=sold,
        sessions=len(sessions),
    )


class GrossRange(BaseModel):
    """Интервал сборов с включёнными границами."""

    model_config = ConfigDict(frozen=True)

    low: Decimal
    high: Decimal
    currency: str
    label: str
    sold: int
    sessions: int

    @model_validator(mode="after")
    def _bounds(self) -> "GrossRange":
        if self.low > self.high:
            raise ValueError(f"range low ({self.low}) exceeds high ({self.high})")
        return self

    def contains(self, value: Decimal | float | int) -> bool:
        v = Decimal(str(value))
        return self.low <= v <= self.high

    def overlaps(self, other: "GrossRange") -> bool:
        if other.currency != self.currency:
            raise ValueError("currency must match before comparing ranges")
        return self.low <= other.high and other.low <= self.high


def compare_to_official(
    range: GrossRange,
    official_gross: Decimal | float | int | None,
    official_currency: str | None = None,
    official_label: str = "first weekend",
) -> dict:
    """Сверяет диапазон с официальным агрегатом (без воспроизведения итога).

    Возвращает словарь со статусом; официальный агрегат — эталон, а не вход
    модели: он публикуется после события и не восстанавливается по местам.
    """
    if official_gross is None:
        return {
            "status": "no-official",
            "detail": "official aggregate not supplied — no comparison",
        }
    if official_currency is not None and official_currency != range.currency:
        return {
            "status": "currency-mismatch",
            "detail": f"official aggregate is {official_currency}, range is {range.currency}",
            "official_gross": Decimal(str(official_gross)),
            "official_label": official_label,
        }
    official = Decimal(str(official_gross))
    if range.contains(official):
        return {
            "status": "official-inside-range",
            "detail": f"official {official_label} gross ({official} {range.currency}) falls inside [{range.low} .. {range.high}]",
            "official_gross": official,
            "official_label": official_label,
        }
    if official < range.low:
        return {
            "status": "below-range",
            "detail": f"official {official_label} gross ({official} {range.currency}) is below the estimated range [{range.low} .. {range.high}]",
            "official_gross": official,
            "official_label": official_label,
        }
    return {
        "status": "above-range",
        "detail": f"official {official_label} gross ({official} {range.currency}) is above the estimated range [{range.low} .. {range.high}]",
        "official_gross": official,
        "official_label": official_label,
    }
