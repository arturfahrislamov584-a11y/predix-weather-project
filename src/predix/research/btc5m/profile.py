"""Профиль контракта BTC Up/Down 5m.

Один контракт — 5-минутный интервал UTC [start, end) с границами, кратными
5 минутам. Правила взяты из правил контракта Polymarket (rules_url): исход Up
выигрывает, если цена BTC/USD на момент конца окна >= цены на момент начала
окна. Источник — поток Chainlink BTC/USD. Правила НЕ парсятся с страницы:
профиль явно задаётся из проверенной записи правил.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

WINDOW_SECONDS = 300  # 5 минут
WINDOW_MINUTES = 5
SOURCE_NAME = "chainlink_btc_usd"
SOURCE_URL = "https://data.chain.link/streams/btc-usd"


@dataclass(frozen=True)
class ContractProfile:
    """Правила одного 5-минутного контракта Up/Down."""

    rules_url: str
    interval_label: str  # человекочитаемая подпись окна
    window_seconds: int = WINDOW_SECONDS
    source_name: str = SOURCE_NAME
    source_url: str = SOURCE_URL
    price_precision: int = 2  # знаки после запятой в цене источника
    equality_rule: str = "end_ge_start"

    def __post_init__(self) -> None:
        if self.window_seconds != WINDOW_SECONDS:
            raise ValueError("профиль описывает только 5-минутные окна")
        if self.equality_rule != "end_ge_start":
            raise ValueError(f"неизвестное правило равенства: {self.equality_rule}")

    def interval_bounds(self, start: datetime) -> tuple[datetime, datetime]:
        """Границы интервала [start, end) в UTC."""
        if start.tzinfo is None or start.utcoffset() is None:
            raise ValueError("start должен быть aware datetime")
        s = start.astimezone(timezone.utc)
        if s.second != 0 or s.microsecond != 0:
            raise ValueError("start должен быть на границе минуты контракта")
        if s.minute % WINDOW_MINUTES != 0:
            raise ValueError("start должен быть кратен окну контракта (5 минут UTC)")
        return s, s + timedelta(seconds=self.window_seconds)

    def outcome_for(self, start_price: Decimal | None, end_price: Decimal | None) -> str:
        """Исход по правилам контракта: end >= start -> Up, иначе Down.

        None на любом из концов -> 'not_determined' (правила не дают замены).
        """
        if start_price is None or end_price is None:
            return "not_determined"
        return "up" if end_price >= start_price else "down"


EXAMPLE_PROFILE = ContractProfile(
    rules_url="https://polymarket.com/event/btc-updown-5m-1777122300",
    interval_label="2026-04-25 13:05–13:10 UTC (09:05–09:10 AM ET)",
    source_name=SOURCE_NAME,
    source_url=SOURCE_URL,
    price_precision=2,
    equality_rule="end_ge_start",
)

# Границы примера контракта (Apr 25, 9:05–9:10 AM ET = 13:05–13:10 UTC).
EXAMPLE_START = datetime(2026, 4, 25, 13, 5, 0, tzinfo=timezone.utc)
EXAMPLE_END = datetime(2026, 4, 25, 13, 10, 0, tzinfo=timezone.utc)
EXAMPLE_PRICE_TO_BEAT = Decimal("77600.97")
