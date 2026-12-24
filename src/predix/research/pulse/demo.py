"""Синтетический демонстрационный пример Market Pulse.

Чисто исследовательский пример для проверки логики детекции. Не является
наблюдением: все значения вымышлены, никаких реальных данных здесь нет.

В примере есть ожидаемые проблемы:
- один всплеск с двумя срабатываниями → один эпизод вверх;
- понижение на 10 пп → один эпизод вниз;
- разрыв ряда 20 минут → эпизод закрывается на разрыве, не пересекает его;
- дубль снимка (тот же момент fetched_at) → дубликат отфильтровывается;
- снимок без bid → отбрасывается с диагностикой;
- горизонты +15/+30 мин относительно детекции, включая gap_spanned.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .core import SnapshotRow

BASE = datetime(2026, 12, 24, 0, 0, 0, tzinfo=timezone.utc)


def _row(minutes: int, bid: float | None, ask: float | None, snapshot_id: int | None) -> SnapshotRow:
    return SnapshotRow(
        snapshot_id=snapshot_id,
        fetched_at=(BASE + timedelta(minutes=minutes)).isoformat(),
        best_bid=bid,
        best_ask=ask,
        bid_depth=10.0,
        ask_depth=10.0,
        kind="demo",
    )


def build_demo_rows() -> list[SnapshotRow]:
    rows = [
        _row(0, 0.34, 0.36, 1),
        _row(5, 0.47, 0.49, 2),
        _row(10, 0.48, 0.50, 3),
        _row(15, 0.39, 0.41, 4),
        _row(20, 0.29, 0.31, 5),
        _row(25, 0.27, 0.29, 6),
        _row(45, 0.54, 0.56, 7),   # разрыв 20 мин (без снимков 00:30..00:45)
        _row(50, 0.59, 0.61, 8),
        _row(50, 0.59, 0.61, 9),   # дубль момента 00:50
        _row(60, None, 0.70, 10),  # потеря bid → недопустимый снимок
    ]
    return rows


def demo_event() -> tuple[str, str, str | None, datetime]:
    """(event_id, outcome_id, station_id, end_at) для демонстрационного ряда."""
    return (
        "demo:synthetic:1",
        "demo-outcome:1",
        "DEMO",
        datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc),
    )
