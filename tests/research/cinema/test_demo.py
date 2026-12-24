"""Демонстрационный синтетический набор: валидность и честная маркировка."""
from datetime import timezone

from predix.research.cinema.demo import demo_release, demo_sessions, demo_utc_session, SYNTHETIC_NOTE


def test_demo_release_is_valid_and_clearly_synthetic():
    release = demo_release()
    assert release.evidence == "unverified"
    assert "SYNTHETIC" in release.notes
    assert release.official_first_weekend_gross is None
    assert release.official_total_gross is None


def test_demo_sessions_are_valid():
    release = demo_release()
    sessions = demo_sessions()
    assert len(sessions) == 3
    assert release.expected_sessions == 4  # пропуск наблюдения, не ноль продаж
    for s in sessions:
        assert s.release_id == release.release_id
        assert s.sold + s.blocked + s.unknown <= s.capacity
        assert s.free >= 0


def test_demo_utc_boundary_session_shows_local_day_shift():
    s = demo_utc_session()
    assert s.starts_local.tzinfo is timezone.utc
    assert s.service_date("America/New_York") < s.starts_local.date()


def test_demo_note_marker():
    assert "SYNTHETIC" in SYNTHETIC_NOTE
