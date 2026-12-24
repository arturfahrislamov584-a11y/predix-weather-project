"""Идемпотентный повтор и сводка по релизу.

SessionLog гарантирует, что повторная доставка того же сеанса не двигает
итоги: повтор считается «повторным применением», а не новой строкой.
Сводка релиза разделяет проданные, свободные, заблокированные и неизвестные
места и отчётливо помечает пропущенные наблюдения как пропуски, а не как
ноль проданных мест.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .model import ReleaseInfo, Session


class SessionLog:
    """Идемпотентный журнал наблюдений сеансов.

    apply() возвращает True для первого применения и False для повторов того же
    сеанса (release_id + session_id). Итоги не зависят от порядка доставки.
    """

    def __init__(self) -> None:
        self._seen: set[tuple[str, str]] = set()
        self._sessions: list[Session] = []
        self.duplicate_attempts = 0

    def apply(self, session: Session) -> bool:
        key = (session.release_id, session.session_id)
        if key in self._seen:
            self.duplicate_attempts += 1
            return False
        self._seen.add(key)
        self._sessions.append(session)
        return True

    def apply_all(self, sessions) -> int:
        new = 0
        for s in sessions:
            if self.apply(s):
                new += 1
        return new

    def sessions(self) -> list[Session]:
        return list(self._sessions)

    def totals(self) -> dict:
        return {
            "sessions": len(self._sessions),
            "capacity": sum(s.capacity for s in self._sessions),
            "sold": sum(s.sold for s in self._sessions),
            "free": sum(s.free for s in self._sessions),
            "blocked": sum(s.blocked for s in self._sessions),
            "unknown": sum(s.unknown for s in self._sessions),
            "duplicates_ignored": self.duplicate_attempts,
        }


@dataclass
class ReleaseSummary:
    release_id: str
    title: str
    territory: str
    currency: str
    wide_date: str
    timezone: str
    expected_sessions: int | None
    observed_sessions: int
    missing_sessions: int | None  # None — ожидание не задано; число — пропуск (НЕ ноль продаж)
    sold: int
    free: int
    blocked: int
    unknown: int
    sessions_with_zero_sales: int
    sessions_fully_booked_or_sold_out: int
    duplicates_ignored: int = 0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "release_id": self.release_id,
            "title": self.title,
            "territory": self.territory,
            "currency": self.currency,
            "wide_date": self.wide_date,
            "timezone": self.timezone,
            "expected_sessions": self.expected_sessions,
            "observed_sessions": self.observed_sessions,
            "missing_sessions": self.missing_sessions,
            "sold": self.sold,
            "free": self.free,
            "blocked": self.blocked,
            "unknown": self.unknown,
            "sessions_with_zero_sales": self.sessions_with_zero_sales,
            "sessions_fully_booked_or_sold_out": self.sessions_fully_booked_or_sold_out,
            "duplicates_ignored": self.duplicates_ignored,
            "notes": self.notes,
        }


def release_summary(release: ReleaseInfo, sessions, duplicates_ignored: int = 0) -> ReleaseSummary:
    """Сводка по релизу: разные статусы мест раздельно, пропуск — это пропуск."""
    observed = len(sessions)
    expected = release.expected_sessions
    missing: int | None = None
    if expected is not None:
        missing = max(expected - observed, 0)

    notes: list[str] = []
    if missing:
        notes.append(
            f"{missing} of {expected} expected sessions not observed — treated as missing "
            "(not as zero sales); totals are undercounted until they arrive"
        )
    zero_sales = sum(1 for s in sessions if s.sold == 0)
    if zero_sales:
        notes.append(f"{zero_sales} observed sessions sold 0 seats — real zero, not missing")

    return ReleaseSummary(
        release_id=release.release_id,
        title=release.title,
        territory=release.territory,
        currency=release.currency,
        wide_date=release.wide_date.isoformat(),
        timezone=release.timezone,
        expected_sessions=expected,
        observed_sessions=observed,
        missing_sessions=missing,
        sold=sum(s.sold for s in sessions),
        free=sum(s.free for s in sessions),
        blocked=sum(s.blocked for s in sessions),
        unknown=sum(s.unknown for s in sessions),
        sessions_with_zero_sales=zero_sales,
        sessions_fully_booked_or_sold_out=sum(
            1 for s in sessions if s.sold + s.blocked + s.unknown >= s.capacity
        ),
        duplicates_ignored=duplicates_ignored,
        notes=notes,
    )
