"""Проверки штатной загрузки сеансов и режимов отказа."""
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from predix.research.cinema.loader import (
    CinemaLoadError,
    load_release,
    load_sessions,
)
from predix.research.cinema.model import Session
from predix.research.cinema.replay import SessionLog, release_summary

PKG_EXAMPLES = Path(__file__).resolve().parents[3] / "src" / "predix" / "research" / "cinema" / "examples"


def test_load_example_release_is_valid():
    release = load_release(PKG_EXAMPLES / "release.csv")
    assert release.release_id == "demo-release-001"
    assert release.currency == "USD"
    assert release.expected_sessions == 4
    assert release.evidence == "unverified"  # синтетичический пример, не реальный итог


def test_load_example_sessions_are_valid_and_consistent():
    sessions = load_sessions(PKG_EXAMPLES / "sessions.csv")
    assert len(sessions) == 3
    for s in sessions:
        assert s.capacity >= s.sold + s.blocked + s.unknown
        assert s.release_id == "demo-release-001"


def test_loader_reports_missing_columns(tmp_path):
    csv_path = tmp_path / "sessions.csv"
    csv_path.write_text("session_id,release_id\ns1,r1\n", encoding="utf-8")
    with pytest.raises(CinemaLoadError) as exc:
        load_sessions(csv_path)
    assert "missing required columns" in str(exc.value)


def test_loader_reports_line_number_for_bad_capacity(tmp_path):
    csv_path = tmp_path / "sessions.csv"
    csv_path.write_text(
        "session_id,release_id,theater_id,starts_local,capacity,sold,blocked,unknown\n"
        "bad-1,r1,t1,2026-06-14T18:00:00-04:00,0,10,0,0\n",
        encoding="utf-8",
    )
    with pytest.raises(CinemaLoadError) as exc:
        load_sessions(csv_path)
    assert "line 2" in str(exc.value)


def test_loader_rejects_duplicate_session_id(tmp_path):
    csv_path = tmp_path / "sessions.csv"
    header = "session_id,release_id,theater_id,starts_local,capacity,sold,blocked,unknown\n"
    row = "s1,r1,t1,2026-06-14T18:00:00-04:00,100,10,0,0\n"
    csv_path.write_text(header + row + row, encoding="utf-8")
    with pytest.raises(CinemaLoadError) as exc:
        load_sessions(csv_path)
    assert "duplicate session_id" in str(exc.value)
    assert "line 3" in str(exc.value)


def test_loader_rejects_capacity_overflow(tmp_path):
    csv_path = tmp_path / "sessions.csv"
    csv_path.write_text(
        "session_id,release_id,theater_id,starts_local,capacity,sold,blocked,unknown\n"
        "s1,r1,t1,2026-06-14T18:00:00-04:00,100,80,30,0\n",
        encoding="utf-8",
    )
    with pytest.raises(CinemaLoadError) as exc:
        load_sessions(csv_path)
    assert "exceeds capacity" in str(exc.value)


def test_loader_rejects_naive_datetime(tmp_path):
    csv_path = tmp_path / "sessions.csv"
    csv_path.write_text(
        "session_id,release_id,theater_id,starts_local,capacity,sold,blocked,unknown\n"
        "s1,r1,t1,2026-06-14T18:00:00,100,10,0,0\n",
        encoding="utf-8",
    )
    with pytest.raises(CinemaLoadError) as exc:
        load_sessions(csv_path)
    assert "timezone offset" in str(exc.value)


def test_loader_reports_release_with_bad_date(tmp_path):
    csv_path = tmp_path / "release.csv"
    csv_path.write_text(
        "release_id,title,territory,currency,wide_date,timezone,expected_sessions,"
        "official_first_weekend_gross,official_total_gross,official_source_url,"
        "official_checked_at,evidence,notes\n"
        "r1,T,US,USD,not-a-date,America/New_York,,,\n",
        encoding="utf-8",
    )
    with pytest.raises(CinemaLoadError):
        load_release(csv_path)


def test_loader_release_from_empty_file(tmp_path):
    csv_path = tmp_path / "release.csv"
    csv_path.write_text(
        "release_id,title,territory,currency,wide_date,timezone,expected_sessions,"
        "official_first_weekend_gross,official_total_gross,official_source_url,"
        "official_checked_at,evidence,notes\n",
        encoding="utf-8",
    )
    with pytest.raises(CinemaLoadError):
        load_release(csv_path)


# --- повтор сеанса и сводка: пропуск наблюдения

def test_session_log_is_idempotent():
    tz = timezone.utc
    sessions = [
        Session(
            session_id="s1", release_id="r1", theater_id="t1",
            starts_local=datetime(2026, 6, 14, 18, 0, tzinfo=tz),
            capacity=100, sold=50, blocked=10, unknown=5,
        ),
        Session(
            session_id="s2", release_id="r1", theater_id="t1",
            starts_local=datetime(2026, 6, 14, 21, 0, tzinfo=tz),
            capacity=100, sold=40, blocked=0, unknown=0,
        ),
    ]
    log = SessionLog()
    first = log.apply_all(sessions)
    second = log.apply_all(sessions)  # повторная доставка того же журнала
    assert first == 2
    assert second == 0
    assert log.duplicate_attempts == 2
    assert log.totals()["sold"] == 90


def test_session_log_is_order_independent():
    tz = timezone.utc
    sessions = [
        Session(session_id="s1", release_id="r1", theater_id="t1",
                starts_local=datetime(2026, 6, 14, 18, 0, tzinfo=tz),
                capacity=100, sold=1, blocked=0, unknown=0),
        Session(session_id="s2", release_id="r1", theater_id="t1",
                starts_local=datetime(2026, 6, 14, 21, 0, tzinfo=tz),
                capacity=100, sold=2, blocked=0, unknown=0),
    ]
    log_a, log_b = SessionLog(), SessionLog()
    log_a.apply_all(sessions)
    log_b.apply_all(reversed(sessions))
    assert log_a.totals() == log_b.totals()


def test_summary_marks_missing_observation_not_zero_sales():
    from predix.research.cinema.model import ReleaseInfo
    release = ReleaseInfo(
        release_id="r1", title="T", territory="US", currency="USD",
        wide_date=date(2026, 6, 14), timezone="America/New_York",
        expected_sessions=4,
    )
    tz = timezone.utc
    observed = [
        Session(session_id="s1", release_id="r1", theater_id="t1",
                starts_local=datetime(2026, 6, 14, 18, 0, tzinfo=tz),
                capacity=100, sold=0, blocked=0, unknown=0),
        Session(session_id="s2", release_id="r1", theater_id="t1",
                starts_local=datetime(2026, 6, 14, 21, 0, tzinfo=tz),
                capacity=100, sold=30, blocked=0, unknown=0),
    ]
    summary = release_summary(release, observed)
    assert summary.observed_sessions == 2
    assert summary.missing_sessions == 2
    assert summary.sessions_with_zero_sales == 1
    assert summary.sold == 30
    assert any("missing" in note.lower() or "пропуск" in note.lower() for note in summary.notes)
