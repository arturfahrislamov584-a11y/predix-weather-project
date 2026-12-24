"""Тесты диагностики сбора данных теневого режима."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from predix.research.health.demo import (
    build_demo_db,
    demo_config,
    demo_go_no_go,
    DEMO_START,
    DEMO_END,
)
from predix.research.health.core import build_report, report_text


def _report_for(db_path, conn, **kwargs):
    start = kwargs.pop("start", DEMO_START)
    end = kwargs.pop("end", DEMO_END)
    return build_report(
        conn, start=start, end=end,
        shadow=demo_config(), go_no_go=demo_go_no_go(),
        source_label="demo", **kwargs,
    )


def _intraday(report):
    return next(j for j in report["jobs"] if j["job_name"] == "intraday")


def test_demo_reports_gap_20_minutes_flagged():
    db_path, conn = build_demo_db()
    try:
        report = _report_for(db_path, conn)
        intraday = _intraday(report)
        flagged = [g for g in intraday["gaps"] if g["flagged"]]
        assert any(abs(g["minutes"] - 20.0) < 0.5 and g["kind"] == "between" for g in flagged)
    finally:
        conn.close()


def test_demo_detects_stalled_running_job():
    db_path, conn = build_demo_db()
    try:
        report = _report_for(db_path, conn)
        intraday = _intraday(report)
        assert intraday["running"] == 1
        assert intraday["partial"] == 1
        assert intraday["failed"] == 1
        assert intraday["success"] == 7
    finally:
        conn.close()


def test_demo_detects_missing_outcome_and_late_forecast():
    db_path, conn = build_demo_db()
    try:
        report = _report_for(db_path, conn)
        st = next(s for s in report["stations"] if s["station_id"] == "KLGA")
        assert st["missing_outcome_events"] == 1
        assert st["forecast"]["late"] == 1
        assert st["forecast"]["covered"] == 0
        assert st["forecast"]["events_total"] == 1
        assert st["forecast"]["share_on_time"] == 0.0
    finally:
        conn.close()


def test_demo_reports_alerts_and_staleness():
    """Алерт missed_run и свежесть последнего полного снимка показываются в отчёте."""
    db_path, conn = build_demo_db()
    try:
        report = _report_for(db_path, conn)
        alerts = report["alerts"]
        assert any(a["job_name"] == "intraday" and a["kind"] == "missed_run" and a["count"] == 1 for a in alerts)
        assert report["counts"]["total_alerts"] == 1
        st = next(s for s in report["stations"] if s["station_id"] == "KLGA")
        assert st["last_full_snapshot_at"] == "2026-12-23T12:25:00Z"
        assert st["last_full_snapshot_age_minutes"] == 65.0
        text = report_text(report)
        assert "Алерты заданий" in text
        assert "missed_run" in text
        assert "65.0" in text
    finally:
        conn.close()


def test_empty_period_marked_no_data():
    """Пустой период и отсутствие данных → статус «нет данных», без чисел."""
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
    CREATE TABLE job_runs (job_name TEXT, run_key TEXT, started_at TEXT, finished_at TEXT, status TEXT, counters_json TEXT, error TEXT, PRIMARY KEY (job_name, run_key));
    CREATE TABLE events (event_id TEXT PRIMARY KEY, station_id TEXT, end_at TEXT, outcomes_count INTEGER);
    CREATE TABLE market_snapshots (snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT, outcome_id TEXT, token_id TEXT, side TEXT, fetched_at TEXT, source_ts TEXT, book_hash TEXT, best_bid TEXT, best_ask TEXT, bids_json TEXT, asks_json TEXT, snapshot_kind TEXT);
    CREATE TABLE forecast_runs (source TEXT, model TEXT, location_key TEXT, run_time TEXT, product TEXT, latitude REAL, longitude REAL, first_seen_at TEXT, ingested_at TEXT, raw_sha256 TEXT, values_count INTEGER, status TEXT, PRIMARY KEY (source, model, location_key, run_time, product));
    """)
    try:
        report = build_report(
            conn, start=DEMO_START, end=DEMO_END,
            shadow=demo_config(), go_no_go=demo_go_no_go(),
            source_label="empty",
        )
        assert report["counts"]["total_runs"] == 0
        assert report["counts"]["events_in_period"] == 0
        text = report_text(report)
        assert "нет данных" in text.lower()
    finally:
        conn.close()


def test_repeated_calculation_is_deterministic():
    """Два запуска на одном срезе дают одинаковый отчёт (кроме времени сборки)."""
    db_path, conn = build_demo_db()
    try:
        r1 = _report_for(db_path, conn, now=datetime(2026, 12, 23, 13, 30, tzinfo=timezone.utc))
        r2 = _report_for(db_path, conn, now=datetime(2026, 12, 23, 13, 30, tzinfo=timezone.utc))
        # Убираем метку сборки и сравниваем остальное байт-в-байт
        for r in (r1, r2):
            r.pop("now")
        import json
        assert json.dumps(r1, ensure_ascii=False, sort_keys=True, default=str) == \
               json.dumps(r2, ensure_ascii=False, sort_keys=True, default=str)
        assert report_text(r1) == report_text(r2)
    finally:
        conn.close()


def test_report_text_shows_station_summary_and_edges():
    db_path, conn = build_demo_db()
    try:
        report = _report_for(db_path, conn)
        text = report_text(report)
        assert "KLGA" in text
        assert "edge-start" in text
        assert "edge-end" in text
        assert "20.0" in text
        assert "Своевременность прогноза" in text
        assert "накануне" in text
    finally:
        conn.close()


def test_eve_run_for_matches_archive_run():
    """Выпуск «накануне» для дня D — последний 12Z UTC до местного полудня D-1."""
    from datetime import date
    from predix.research.health.core import eve_run_for

    assert eve_run_for(date(2026, 12, 24), "America/New_York") == "2026-12-23T12:00:00Z"
    assert eve_run_for(date(2026, 12, 24), "America/Los_Angeles") == "2026-12-23T12:00:00Z"
    assert eve_run_for(date(2026, 12, 24), "America/Chicago") == "2026-12-23T12:00:00Z"


def test_forecast_timeliness_checked_for_event_day_eve_run():
    """Ранний выпуск другого дня не засчитывается будущему событию как своевременный."""
    from datetime import datetime, timezone

    wide_end = datetime(2026, 12, 25, tzinfo=timezone.utc)
    db_path, conn = build_demo_db()
    try:
        # событие на следующий день: выпуск «накануне» (12Z 2026-12-23) в демо-базе отсутствует
        conn.execute(
            "INSERT INTO events(event_id, station_id, end_at, outcomes_count) VALUES (?, ?, ?, ?)",
            ("polymarket:demo-klga-2", "KLGA", "2026-12-24T12:00:00Z", 2),
        )
        conn.commit()
        report = _report_for(db_path, conn, end=wide_end)
        st = next(s for s in report["stations"] if s["station_id"] == "KLGA")
        fc = st["forecast"]
        assert fc["events_total"] == 2
        assert fc["covered"] == 0
        assert fc["late"] == 1
        assert fc["missing"] == 1
        ev2 = next(e for e in fc["events"] if e["event_id"] == "polymarket:demo-klga-2")
        assert ev2["status"] == "missing"
        assert ev2["eve_run_time"] == "2026-12-23T12:00:00Z"
        assert ev2["decision_at"] == "2026-12-23T23:00:00Z"  # T-1 18:00 America/New_York (EST)
        assert ev2["lag_minutes"] is None

        # записываем выпуск 2026-12-23T12:00Z за час до момента решения (23:00Z)
        for model in ("ecmwf_ifs", "gfs_global"):
            conn.execute(
                "INSERT INTO forecast_runs(source, model, location_key, run_time, product, latitude, longitude, "
                "first_seen_at, ingested_at, raw_sha256, values_count, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("open_meteo_single_runs", model, "40.7769,-73.874", "2026-12-23T12:00:00Z",
                 "hourly temperature_2m", 40.7769, -73.874, "2026-12-23T22:00:00Z",
                 "2026-12-23T22:00:00Z", "h", 48, "INGESTED"),
            )
        conn.commit()
        report = _report_for(db_path, conn, end=wide_end)
        st = next(s for s in report["stations"] if s["station_id"] == "KLGA")
        fc = st["forecast"]
        assert fc["covered"] == 1
        assert fc["late"] == 1
        assert fc["missing"] == 0
        assert fc["share_on_time"] == 0.5
        ev2 = next(e for e in fc["events"] if e["event_id"] == "polymarket:demo-klga-2")
        assert ev2["status"] == "on_time"
        assert ev2["ready_at"] == "2026-12-23T22:00:00Z"
        assert ev2["lag_minutes"] == -60.0
    finally:
        conn.close()
