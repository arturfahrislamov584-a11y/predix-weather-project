"""Синтетический демонстрационный набор.

Демонстрация служит для проверки схемы и механик: валидный релиз, три
наблюдаемых сеанса при четырёх ожидаемых (пропуск — не ноль продаж), и
временной границей, показывающей сдвиг часовой зоны.

Все данные — вымышленные: никаких реальных продаж, чисел и залов нет.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from .model import ReleaseInfo, Session

SYNTHETIC_NOTE = "SYNTHETIC — synthetic demo data; no real sales, theaters or totals"


def demo_release() -> ReleaseInfo:
    return ReleaseInfo(
        release_id="demo-release-001",
        title="Demo Feature (SYNTHETIC)",
        territory="US",
        currency="USD",
        wide_date=date(2026, 12, 26),
        timezone="America/New_York",
        expected_sessions=4,
        official_first_weekend_gross=None,
        official_total_gross=None,
        official_source_url=None,
        official_checked_at=None,
        evidence="unverified",
        notes=SYNTHETIC_NOTE,
    )


def demo_sessions() -> list[Session]:
    tz = ZoneInfo("America/New_York")
    # Сдвиг часовой зоны: 02:00 UTC 2026-06-14 — это 22:00 предыдущего дня в Нью-Йорке.
    # Sessions carry the local theater time as-is; the service-date computation
    # must move it to the correct local calendar day.
    return [
        Session(
            session_id="demo-session-001",
            release_id="demo-release-001",
            theater_id="demo-theater-a",
            starts_local=datetime(2026, 12, 26, 18, 0, tzinfo=tz),
            capacity=250,
            sold=180,
            blocked=20,
            unknown=10,
        ),
        Session(
            session_id="demo-session-002",
            release_id="demo-release-001",
            theater_id="demo-theater-a",
            starts_local=datetime(2026, 12, 26, 21, 30, tzinfo=tz),
            capacity=250,
            sold=230,
            blocked=20,
            unknown=0,
        ),
        Session(
            session_id="demo-session-003",
            release_id="demo-release-001",
            theater_id="demo-theater-b",
            starts_local=datetime(2026, 12, 27, 9, 15, tzinfo=tz),
            capacity=120,
            sold=0,
            blocked=15,
            unknown=0,
        ),
    ]


def demo_utc_session() -> Session:
    """Сессия на UTC-границе суток, чтобы показать сдвиг местной даты."""
    return Session(
        session_id="demo-session-utc-boundary",
        release_id="demo-release-001",
        theater_id="demo-theater-b",
        starts_local=datetime(2026, 12, 27, 2, 0, tzinfo=timezone.utc),
        capacity=120,
        sold=40,
        blocked=10,
        unknown=0,
    )
