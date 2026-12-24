"""Модуль панели одного события и журнала отказов (09 «Панель и уведомления»).

Читает локальные отчёты (data/decisions/*.json, reports/eval/timing.json),
собирает список событий и готовит автономный HTML-документ. Данные —
только для чтения; внешние строки экранируются перед вставкой.
"""
from __future__ import annotations

from .core import (
    DEFAULT_ARCHIVE_LIMIT,
    REPO_ROOT,
    DashboardEvent,
    build_payload,
    count_fields,
    load_paper_events,
    load_archive_events,
    lookup_station,
    fmt_money,
    fmt_prob,
    fmt_dt,
    fmt_snapshot,
    esc,
)
from .demo import demo_failure
from .notify import (
    NotifyError,
    Notification,
    build_notification,
    dedup_key,
    deliver,
    format_notification,
    validate_rule_version,
)
from .page import render_html

__all__ = [
    "DEFAULT_ARCHIVE_LIMIT",
    "REPO_ROOT",
    "DashboardEvent",
    "build_payload",
    "count_fields",
    "load_paper_events",
    "load_archive_events",
    "lookup_station",
    "fmt_money",
    "fmt_prob",
    "fmt_dt",
    "fmt_snapshot",
    "esc",
    "demo_failure",
    "render_html",
    "NotifyError",
    "Notification",
    "build_notification",
    "dedup_key",
    "deliver",
    "format_notification",
    "validate_rule_version",
]
