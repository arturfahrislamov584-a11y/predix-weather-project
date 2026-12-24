"""Метрики задержки доставки и частоты тиков Chainlink BTC/USD.

Задержка одного тика: `source_ts -> received_at` (секунды).
Интервал между тиками: разница `source_ts` соседних уникальных тиков.

Важно: пакетная загрузка истории (один HTTP-запрос) выставляет всем тикам
одно время получения — по такой записи тиковую задержку измерить нельзя.
Задержка измеряется только при потиковой записи (живой поток или опрос,
где время получения фиксируется для каждого нового тика).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import timezone

from .messages import Message


def _percentile(sorted_values: list[float], q: float) -> float:
    """Перцентиль линейной интерполяцией по уже отсортированному списку."""
    if not sorted_values:
        raise ValueError("пустой список")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    pos = (len(sorted_values) - 1) * q
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return float(sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac)


@dataclass(frozen=True)
class LagStats:
    """Статистика задержки source_ts -> received_at (секунды)."""

    count: int
    min_seconds: float | None
    median_seconds: float | None
    mean_seconds: float | None
    p95_seconds: float | None
    max_seconds: float | None
    negative_count: int = 0  # received_at раньше source_ts: рассинхрон часов

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class TickIntervalStats:
    """Статистика интервалов между уникальными тиками по source_ts."""

    count: int
    min_seconds: float | None
    median_seconds: float | None
    mean_seconds: float | None
    max_seconds: float | None

    def to_dict(self) -> dict:
        return asdict(self)


def lag_stats(messages: list[Message]) -> LagStats:
    """Задержка source_ts -> received_at по каждому сообщению."""
    if not messages:
        return LagStats(0, None, None, None, None, None, 0)
    lags = [(m.received_at - m.source_ts).total_seconds() for m in messages]
    ordered = sorted(lags)
    negative = sum(1 for v in lags if v < 0)
    return LagStats(
        count=len(lags),
        min_seconds=ordered[0],
        median_seconds=_percentile(ordered, 0.5),
        mean_seconds=sum(lags) / len(lags),
        p95_seconds=_percentile(ordered, 0.95),
        max_seconds=ordered[-1],
        negative_count=negative,
    )


def tick_interval_stats(messages: list[Message]) -> TickIntervalStats:
    """Интервалы между соседними уникальными тиками по source_ts."""
    stamps = sorted({m.source_ts for m in messages})
    if len(stamps) < 2:
        return TickIntervalStats(0, None, None, None, None)
    gaps = [(b - a).total_seconds() for a, b in zip(stamps, stamps[1:])]
    ordered = sorted(gaps)
    return TickIntervalStats(
        count=len(gaps),
        min_seconds=ordered[0],
        median_seconds=_percentile(ordered, 0.5),
        mean_seconds=sum(gaps) / len(gaps),
        max_seconds=ordered[-1],
    )


def _received_at_mode(messages: list[Message], declared: str | None) -> str:
    if declared:
        return declared
    if not messages:
        return "none"
    if len({m.received_at for m in messages}) <= 1:
        return "collection_time"
    return "per_tick"


def analyze_messages(messages: list[Message], *, received_at_mode: str | None = None) -> dict:
    """Полный разбор задержки и рекомендация частоты решения.

    `received_at_mode`:
      - "per_tick" / "poll_observed" — время получения записано для каждого тика;
      - "collection_time" — одно время на пакет; тиковая задержка не измерима;
      - None — определяется эвристикой (все received_at равны -> collection_time).
    """
    mode = _received_at_mode(messages, received_at_mode)
    lags = lag_stats(messages)
    ticks = tick_interval_stats(messages)
    period_start = min((m.source_ts for m in messages), default=None)
    period_end = max((m.source_ts for m in messages), default=None)

    if messages and mode in ("per_tick", "poll_observed") and lags.count > 0:
        offset = int(math.ceil(max(lags.p95_seconds or 0.0, 0.0)))
        recommendation = {
            "tick_level_lag_measured": True,
            "recommended_frequency": (
                f"1 окончательное решение за окно, decision_at = end + {offset}с "
                f"(по p95 задержки тика)"
            ),
            "suggested_decision_offset_seconds": offset,
            "intra_window_decisions": "допустимы как предварительные, не окончательные",
            "rationale": (
                f"измерена потиковая задержка: медиана {(lags.median_seconds or 0):.1f}с, "
                f"p95 {(lags.p95_seconds or 0):.1f}с, макс {(lags.max_seconds or 0):.1f}с; "
                "окончательным считается решение после получения тика конца окна"
            ),
        }
    else:
        recommendation = {
            "tick_level_lag_measured": False,
            "recommended_frequency": "1 решение за окно, на границе (end, как decision_at по умолчанию)",
            "suggested_decision_offset_seconds": None,
            "intra_window_decisions": "допустимы как предварительные, не окончательные",
            "rationale": (
                "тиковая задержка source_ts -> received_at не измерена: "
                "нет потиковых времён получения (пакетная запись или нет данных); "
                "остаётся оценка по закрытию рынка 22–54с после границы"
            ),
        }

    return {
        "message_count": len(messages),
        "received_at_mode": mode,
        "period_start": period_start.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if period_start else None,
        "period_end": period_end.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if period_end else None,
        "lag_seconds": lags.to_dict(),
        "tick_interval_seconds": ticks.to_dict(),
        "decision_frequency": recommendation,
    }
