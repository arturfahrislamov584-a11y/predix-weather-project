"""Демонстрационная запись об отказах (не реальные данные).

Синтетическая заявка, которая была отклонена, чтобы проверить рендеринг
журнала отказов. Все поля — условные, не принадлежат настоящему событию.
"""
from __future__ import annotations

from .core import DashboardEvent, count_fields

DEMO_UID = "demo:rejected-klga-2026-12-23"
DEMO_DECISION_AT = "2026-12-23T07:10:00Z"


def demo_failure() -> DashboardEvent:
    fields = [True, True, True, True, True, True, True, False]
    present, total = count_fields(fields, 8, [])
    missing = ["расчёт"]

    return DashboardEvent(
        uid=DEMO_UID,
        kind="demo",
        station="KLGA",
        event_id="demo:rejected-klga-2026-12-23",
        event_slug=None,
        day="2026-12-23",
        title="Демо-отказ · KLGA 2026-12-23 (синтетическое событие)",
        status="REJECTED",
        status_label="Отказан",
        price=0.61,
        price_note="ask (условная)",
        volume=100.0,
        pnl=None,
        hit=None,
        source_file="демо (встроенная выборка)",
        source_label="Демонстрационная запись отказа (не факт)",
        decision_at=DEMO_DECISION_AT,
        settlement=None,
        forecast={
            "run_time": "2026-12-22T12:00:00Z",
            "T": 60.1,
            "T2": 60.1,
            "day": "2026-12-23",
            "label": "58°F to 59°F",
            "prob": 0.21,
            "errors_n": None,
        },
        reject_reason="edge 0,021 ниже min_edge 0,05 (min_edge зафиксирован конфигурацией)",
        completeness_present=present,
        completeness_total=total,
        fields_missing=missing,
        note="Синтетическая запись отказа. Не данные настоящего события; не смешивать с реальными наблюдениями.",
    )
