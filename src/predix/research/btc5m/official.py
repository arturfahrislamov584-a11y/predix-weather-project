"""Официальные результаты 5 подряд идущих интервалов контракта BTC Up/Down 5m.

Данные взяты из официального API Polymarket (gamma-api.polymarket.com),
сверены 2026-12-24. Это ОФИЦИАЛЬНЫЕ значения контракта, не синтетика.
Никаких заявок не делалось: только чтение публичных страниц контрактов.

Источник каждого поля:
- priceToBeat / finalPrice — eventMetadata.priceToBeat / eventMetadata.finalPrice
  (цена по Chainlink BTC/USD, расчётный источник контракта);
- official_outcome — outcomePrices из markets[].outcomePrices
  (["1","0"] = Up, ["0","1"] = Down);
- official_closed_at — markets[].closedTime (время закрытия рынка).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal


@dataclass(frozen=True)
class OfficialInterval:
    """Официальные данные одного завершившегося контракта."""

    start_epoch: int
    interval_start: datetime
    interval_end: datetime
    price_to_beat: Decimal
    final_price: Decimal
    official_outcome: str  # "up" | "down"
    official_closed_at: datetime
    source_url: str

    @property
    def resolution_delay_seconds(self) -> float:
        return (self.official_closed_at - self.interval_end).total_seconds()

    def __post_init__(self) -> None:
        if self.official_outcome not in ("up", "down"):
            raise ValueError(f"неизвестный официальный исход: {self.official_outcome}")


def _d(epoch: int) -> datetime:
    return datetime.fromtimestamp(epoch, tz=timezone.utc)


# Пять последовательных окон 2026-04-25 13:00–13:25 UTC.
# bound end = start + 5 минут; closedTime из API (момент закрытия рынка).
OFFICIAL_INTERVALS = [
    OfficialInterval(
        start_epoch=1777122000,
        interval_start=_d(1777122000),
        interval_end=_d(1777122300),
        price_to_beat=Decimal("77574.1917899385"),
        final_price=Decimal("77600.96764578616"),
        official_outcome="up",
        official_closed_at=_d(1777122300 + 22),
        source_url="https://gamma-api.polymarket.com/events?slug=btc-updown-5m-1777122000",
    ),
    OfficialInterval(
        start_epoch=1777122300,
        interval_start=_d(1777122300),
        interval_end=_d(1777122600),
        price_to_beat=Decimal("77600.96764578616"),
        final_price=Decimal("77630.12462"),
        official_outcome="up",
        official_closed_at=_d(1777122600 + 22),
        source_url="https://gamma-api.polymarket.com/events?slug=btc-updown-5m-1777122300",
    ),
    OfficialInterval(
        start_epoch=1777122600,
        interval_start=_d(1777122600),
        interval_end=_d(1777122900),
        price_to_beat=Decimal("77630.12462"),
        final_price=Decimal("77660.58554862348"),
        official_outcome="up",
        official_closed_at=_d(1777122900 + 22),
        source_url="https://gamma-api.polymarket.com/events?slug=btc-updown-5m-1777122600",
    ),
    OfficialInterval(
        start_epoch=1777122900,
        interval_start=_d(1777122900),
        interval_end=_d(1777123200),
        price_to_beat=Decimal("77660.58554862348"),
        final_price=Decimal("77637.75778698103"),
        official_outcome="down",
        official_closed_at=_d(1777123200 + 26),
        source_url="https://gamma-api.polymarket.com/events?slug=btc-updown-5m-1777122900",
    ),
    OfficialInterval(
        start_epoch=1777123200,
        interval_start=_d(1777123200),
        interval_end=_d(1777123500),
        price_to_beat=Decimal("77637.75778698103"),
        final_price=Decimal("77654.87010408704"),
        official_outcome="up",
        official_closed_at=_d(1777123500 + 54),
        source_url="https://gamma-api.polymarket.com/events?slug=btc-updown-5m-1777123200",
    ),
]


@dataclass
class OfficialCheck:
    """Результат сверки одного окна с официальными данными."""

    interval: OfficialInterval
    player_outcome: str
    official_match: bool

    @property
    def resolution_delay_seconds(self) -> float:
        return self.interval.resolution_delay_seconds


def verify_intervals(profile):
    """Сверка официальных результатов с правилами профиля.

    Для каждого окна: расчётный исход = up при final >= priceToBeat (как в профиле).
    Повторяем ту же логику, что и в проигрывателе, но на официальных значениях.
    """
    checks = []
    for iv in OFFICIAL_INTERVALS:
        player_outcome = profile.outcome_for(iv.price_to_beat, iv.final_price)
        checks.append(
            OfficialCheck(
                interval=iv,
                player_outcome=player_outcome,
                official_match=player_outcome == iv.official_outcome,
            )
        )
    return checks


def boundary_shares():
    """Проверка границ: finalPrice окна N == priceToBeat окна N+1.

    На границе два окна используют один и тот же тик Chainlink.
    """
    rows = []
    for a, b in zip(OFFICIAL_INTERVALS, OFFICIAL_INTERVALS[1:]):
        shared = a.final_price == b.price_to_beat
        rows.append(
            {
                "boundary": b.interval_start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "final_price_prev": str(a.final_price),
                "price_to_beat_next": str(b.price_to_beat),
                "matches": shared,
            }
        )
    return rows


def resolution_delays():
    """Задержка подтверждения (closedTime - end) по официальным данным."""
    delays = [iv.resolution_delay_seconds for iv in OFFICIAL_INTERVALS]
    return {
        "delays": delays,
        "mean": sum(delays) / len(delays),
        "median": sorted(delays)[len(delays) // 2],
        "max": max(delays),
        "min": min(delays),
    }


def decision_policy() -> dict:
    """Рекомендация частоты решения на основе измеренной задержки закрытия.

    Измерено по 5 официальным интервалам: закрытие рынка на 22–54 с после
    конца окна (медиана 22 с). Тик-уровневая задержка (source_ts -> received_at)
    в этом сеансе недоступна: поток Chainlink вернул HTTP 429.

    Следовательно, единственная честная частота решения — один раз за окно,
    на границе (как и делает проигрыватель по умолчанию). Предварительные
    решения внутри окна нельзя считать окончательными: тик конца окна
    физически не может быть известен точно на границе.
    """
    stats = resolution_delays()
    return {
        "measured_resolution_delay_seconds": {
            "median": stats["median"],
            "mean": round(stats["mean"], 1),
            "max": stats["max"],
            "min": stats["min"],
            "count": len(OFFICIAL_INTERVALS),
        },
        "tick_level_lag": None,
        "tick_level_lag_reason": "поток Chainlink недоступен (HTTP 429 при проверке data.chain.link)",
        "recommended_frequency": "1 решение за окно, на границе (end, как decision_at по умолчанию)",
        "intra_window_decisions": "допустимы как предварительные, не окончательные",
        "rationale": "закрытие рынка наступает 22–54 с после границы; тик конца окна неизвестен точно на границе",
    }
