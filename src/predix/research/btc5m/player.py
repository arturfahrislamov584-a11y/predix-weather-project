"""Локальный проигрыватель сообщений контракта BTC Up/Down 5m.

Принципы воспроизведения:

- Сообщения обрабатываются строго в порядке получения (received_at),
  дубли по message_id схлопываются, конфликты фиксируются.
- Разделяем время источника (source_ts), получения (received_at), решения
  (decision_at — параметр проигрывания) и завершения (completion_at — конец
  проигрывания).
- Для окна [start, end):
    start price — последнее сообщение с source_ts <= start и received_at <= start
      (то, что было известно на момент открытия окна);
    end price — последнее сообщение с source_ts <= end и received_at <= decision_at
      (то, что было известно на момент решения).
- Разрыв на границе (последний кандидат слишком стар для конца окна) —
  статус not_determined (замены в правилах нет).
- Повтор одного и того же набора сообщений даёт тот же исход.

Демонстрационные и реальные данные не смешиваются: проигрывание принимает
только явный набор сообщений.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .messages import Message, dedup, sort_by_receipt
from .profile import ContractProfile

# Порог разрыва в минутах: тихая пауза дольше порога считается потерей связи.
GAP_THRESHOLD_MINUTES = 1


@dataclass
class IntervalResult:
    profile_name: str
    interval_start: datetime
    interval_end: datetime
    start_price: Decimal | None
    start_source_ts: datetime | None
    start_received_at: datetime | None
    end_price: Decimal | None
    end_source_ts: datetime | None
    end_received_at: datetime | None
    decision_at: datetime
    completion_at: datetime
    outcome: str  # "up" | "down" | "not_determined"
    reason: str  # причина, если не определён исход
    used_messages: list[str] = field(default_factory=list)
    duplicates_seen: int = 0
    conflicts_seen: int = 0
    out_of_order_seen: int = 0
    late_messages_seen: int = 0
    gap_before_boundary: bool = False
    gaps: list[dict] = field(default_factory=list)
    official_outcome: str | None = None
    official_match: bool | None = None

    @property
    def is_resolved(self) -> bool:
        return self.outcome in ("up", "down")


def _gaps_between(messages: list[Message], gap_threshold: timedelta) -> list[dict]:
    """Разрывы по source_ts между соседними сообщениями."""
    ordered = sorted(messages, key=lambda m: (m.source_ts, m.received_at, m.message_id))
    out = []
    for prev, cur in zip(ordered, ordered[1:]):
        gap = cur.source_ts - prev.source_ts
        if gap > gap_threshold:
            out.append({
                "type": "source_gap",
                "from_ts": prev.source_ts,
                "to_ts": cur.source_ts,
                "seconds": gap.total_seconds(),
                "message_ids": [prev.message_id, cur.message_id],
            })
    return out


def _receipt_gaps(messages: list[Message], gap_threshold: timedelta) -> list[dict]:
    """Разрывы по received_at между соседними сообщениями (потеря связи)."""
    ordered = sorted(messages, key=lambda m: (m.received_at, m.source_ts, m.message_id))
    out = []
    for prev, cur in zip(ordered, ordered[1:]):
        gap = cur.received_at - prev.received_at
        if gap > gap_threshold:
            out.append({
                "type": "receipt_gap",
                "from_ts": prev.received_at,
                "to_ts": cur.received_at,
                "seconds": gap.total_seconds(),
                "message_ids": [prev.message_id, cur.message_id],
            })
    return out


def replay_interval(
    messages: list[Message],
    profile: ContractProfile,
    interval_start: datetime,
    *,
    decision_at: datetime | None = None,
    gap_minutes: int = GAP_THRESHOLD_MINUTES,
    official_outcome: str | None = None,
) -> IntervalResult:
    """Воспроизвести один интервал контракта.

    По порядку получения: dedup, оценка старта/конца, решение.
    tail messages (после decision_at) фиксируются, но не используются.
    """
    start, end = profile.interval_bounds(interval_start)
    if decision_at is None:
        decision_at = end
    gap_threshold = timedelta(minutes=gap_minutes)

    # только сообщения, которые могут относиться к окну (source_ts <= end)
    scope = [m for m in messages if m.source_ts <= end]
    ordered = sort_by_receipt(scope)
    deduped, counters = dedup(ordered)
    duplicates_seen = counters["duplicates"]
    conflicts_seen = counters["conflicts"]

    # out-of-order: сообщение пришло после давно принятого более позднего по source_ts
    out_of_order_seen = 0
    max_source_ts = None
    for m in deduped:
        if max_source_ts is not None and m.source_ts < max_source_ts:
            out_of_order_seen += 1
        if max_source_ts is None or m.source_ts > max_source_ts:
            max_source_ts = m.source_ts

    # поздние сообщения: пришли после decision_at
    late_messages = [m for m in deduped if m.received_at > decision_at]
    late_messages_seen = len(late_messages)
    available = [m for m in deduped if m.received_at <= decision_at]

    # стартовая цена: последнее сообщение с source_ts <= start, известное к моменту start
    start_candidates = [m for m in available if m.source_ts <= start and m.received_at <= start]
    start_price = None
    start_source_ts = None
    start_received_at = None
    if start_candidates:
        best = max(start_candidates, key=lambda m: m.source_ts)
        start_price = best.price
        start_source_ts = best.source_ts
        start_received_at = best.received_at

    # финальная цена: последнее сообщение с source_ts <= end, известное к decision_at
    end_candidates = [m for m in available if m.source_ts <= end]
    end_price = None
    end_source_ts = None
    end_received_at = None
    if end_candidates:
        best = max(end_candidates, key=lambda m: m.source_ts)
        end_price = best.price
        end_source_ts = best.source_ts
        end_received_at = best.received_at

    gaps = _gaps_between(available, gap_threshold) + _receipt_gaps(available, gap_threshold)

    # разрыв на границе: цена конца окна слишком старая
    gap_before_boundary = bool(
        end_price is not None
        and end_source_ts is not None
        and (end - end_source_ts) > gap_threshold
    )

    outcome = profile.outcome_for(start_price, end_price)
    reason = ""
    if outcome == "not_determined":
        if start_price is None and end_price is None:
            reason = "нет цены на старте и на конце окна"
        elif start_price is None:
            reason = "нет цены на старте окна"
        else:
            reason = "нет цены на конце окна"
    elif gap_before_boundary:
        outcome = "not_determined"
        reason = (
            f"разрыв на границе: последняя цена конца окна — {end_source_ts.strftime('%H:%M:%S')} UTC, "
            f"оканчивается {end.strftime('%H:%M:%S')} UTC"
        )

    official_match = None
    if official_outcome is not None:
        official = official_outcome.strip().lower()
        if official in ("up", "down"):
            if outcome == "not_determined":
                official_match = False
            else:
                official_match = outcome == official
        # "not_determined" oficial — ожидается, что расчётное совпадёт
        elif official == "not_determined":
            official_match = outcome == "not_determined"

    completion_at = max((m.received_at for m in available), default=decision_at)

    used = [m.message_id for m in available if m.source_ts <= end]

    return IntervalResult(
        profile_name=profile.interval_label,
        interval_start=start,
        interval_end=end,
        start_price=start_price,
        start_source_ts=start_source_ts,
        start_received_at=start_received_at,
        end_price=end_price,
        end_source_ts=end_source_ts,
        end_received_at=end_received_at,
        decision_at=decision_at,
        completion_at=completion_at,
        outcome=outcome,
        reason=reason,
        used_messages=used,
        duplicates_seen=duplicates_seen,
        conflicts_seen=conflicts_seen,
        out_of_order_seen=out_of_order_seen,
        late_messages_seen=late_messages_seen,
        gap_before_boundary=gap_before_boundary,
        gaps=gaps,
        official_outcome=official_outcome,
        official_match=official_match,
    )


def result_to_dict(r: IntervalResult) -> dict:
    return {
        "profile": r.profile_name,
        "interval_start": r.interval_start.isoformat().replace("+00:00", "Z"),
        "interval_end": r.interval_end.isoformat().replace("+00:00", "Z"),
        "start_price": str(r.start_price) if r.start_price is not None else None,
        "start_source_ts": _iso(r.start_source_ts),
        "start_received_at": _iso(r.start_received_at),
        "end_price": str(r.end_price) if r.end_price is not None else None,
        "end_source_ts": _iso(r.end_source_ts),
        "end_received_at": _iso(r.end_received_at),
        "decision_at": _iso(r.decision_at),
        "completion_at": _iso(r.completion_at),
        "outcome": r.outcome,
        "reason": r.reason,
        "used_messages": r.used_messages,
        "duplicates_seen": r.duplicates_seen,
        "conflicts_seen": r.conflicts_seen,
        "out_of_order_seen": r.out_of_order_seen,
        "late_messages_seen": r.late_messages_seen,
        "gap_before_boundary": r.gap_before_boundary,
        "gaps": [
            {
                "type": g["type"],
                "from_ts": _iso(g["from_ts"]),
                "to_ts": _iso(g["to_ts"]),
                "seconds": g["seconds"],
                "message_ids": g["message_ids"],
            }
            for g in r.gaps
        ],
        "official_outcome": r.official_outcome,
        "official_match": r.official_match,
    }


def _iso(dt):
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
