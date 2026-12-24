"""Тесты пакета ручного решения по очереди KDEN/KBKF (реальная база, read-only).

Числа — фактические результаты прогона 2026-12-24:
80 событий KDEN/KBKF (2026-08-04 … 2026-10-22), 65 событий KDEN/KDEN
(2026-10-23 … 2026-12-26), переход polymarket:1222343 → polymarket:1228414;
источники: NOAA 61, Wunderground 19; даты в тексте = end_at: 80 из 80.
Статусы не присваиваются (RULES_VERIFIED не выставляется).
"""
from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest

from predix.research.health.core import open_readonly
from predix.research.evidence.review import (
    build_review_package,
    render_review_csv,
    render_review_markdown,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DB = REPO_ROOT / "data" / "predix.db"
REPORTS = REPO_ROOT / "reports" / "research" / "evidence"

QUEUE_COUNT = 80
PROFILE_EVENTS_TOTAL = 145
PROFILE_RULES_COUNT = 65


def _package():
    if not DB.exists():
        pytest.skip("база data/predix.db отсутствует (реальные данные)")
    conn = open_readonly(DB)
    try:
        return build_review_package(conn)
    finally:
        conn.close()


def test_review_package_real_counts():
    pkg = _package()
    a = pkg.analysis
    assert pkg.profile_station == "KDEN"
    assert pkg.rules_station == "KBKF"
    assert pkg.count == QUEUE_COUNT
    assert a["profile_events_total"] == PROFILE_EVENTS_TOTAL
    assert a["profile_rules_count"] == PROFILE_RULES_COUNT
    assert a["date_range"] == ["2026-08-04", "2026-10-22"]
    assert a["distinct_days"] == 80
    assert a["text_dates_match_end_at"] == 80
    assert a["sources"] == {"NOAA": 61, "Wunderground": 19}
    tr = a["transition"]
    assert tr["old_event_id"] == "polymarket:1222343"
    assert tr["old_date"] == "2026-10-22"
    assert tr["new_event_id"] == "polymarket:1228414"
    assert tr["new_date"] == "2026-10-23"
    assert a["profile_meta"]["profile_id"] == "KDEN_daily_max_f"
    assert a["profile_meta"]["verified_by"] is None


def test_review_rows_fragments_findable_and_recommendation():
    pkg = _package()
    conn = open_readonly(DB)
    try:
        descriptions = {
            r["event_id"]: r["description"]
            for r in conn.execute("SELECT event_id, description FROM events WHERE station_id='KDEN'")
        }
    finally:
        conn.close()
    for row in pkg.rows:
        assert row.profile_station == "KDEN"
        assert row.rules_station == "KBKF"
        assert row.recommendation
        assert "Проверить" in row.recommendation
        assert "RULES_VERIFIED" not in row.recommendation
        assert row.rules_fragment
        assert row.rules_line is not None
        low = row.rules_fragment.lower()
        assert "kbkf" in low or "buckley" in low
        # фрагмент действительно находится в тексте события
        assert row.rules_fragment in descriptions[row.event_id]
        assert row.observation_date == row.end_at[:10]
    assert pkg.rows[0].event_id == "polymarket:788525"
    assert pkg.rows[-1].event_id == "polymarket:1222343"


def test_review_csv_structure():
    pkg = _package()
    text = render_review_csv(pkg)
    parsed = list(csv.DictReader(io.StringIO(text)))
    assert len(parsed) == QUEUE_COUNT
    header = text.splitlines()[0].split(",")
    assert header == [
        "event_id", "slug", "profile_station", "rules_station", "observation_date",
        "start_at", "end_at", "rules_line", "rules_fragment", "source", "recommendation",
    ]
    assert parsed[0]["event_id"] == "polymarket:788525"
    assert parsed[0]["observation_date"] == "2026-08-04"
    assert parsed[-1]["event_id"] == "polymarket:1222343"
    assert parsed[-1]["observation_date"] == "2026-10-22"
    assert all(r["profile_station"] == "KDEN" and r["rules_station"] == "KBKF" for r in parsed)
    assert all(r["rules_fragment"] for r in parsed)
    assert all(r["recommendation"] for r in parsed)


def test_review_markdown_content():
    pkg = _package()
    md = render_review_markdown(pkg)
    for token in (
        "Пакет для ручного решения", "KDEN/KBKF", "**80**", "2026-08-04 … 2026-10-22",
        "NOAA 61, Wunderground 19", "polymarket:1222343", "polymarket:1228414",
        "2026-10-22 → 2026-10-23", "Таблица для ручного решения",
        "не присваивается автоматически",
    ):
        assert token in md, token
    table_rows = [l for l in md.splitlines() if l.startswith("| `polymarket:")]
    assert len(table_rows) == QUEUE_COUNT
    assert "polymarket:788525" in table_rows[0]
    assert "polymarket:1222343" in table_rows[-1]


def test_review_export_files_consistent():
    """Выгруженные review_queue.md/.csv соответствуют текущему прогону."""
    md_path = REPORTS / "review_queue.md"
    csv_path = REPORTS / "review_queue.csv"
    if not md_path.exists() or not csv_path.exists():
        pytest.skip("review_queue.md/.csv ещё не выгружены")
    pkg = _package()
    assert md_path.read_text(encoding="utf-8") == render_review_markdown(pkg)
    assert csv_path.read_text(encoding="utf-8") == render_review_csv(pkg)


def test_screen_includes_review_package():
    pkg = _package()
    from predix.research.evidence.compare import compare_versions
    from predix.research.evidence.screen import render_html

    report = compare_versions(
        "Station (KBKF).", "Station (KDEN).",
        old_label="old", new_label="new",
        old_source="test", new_source="test",
    )
    html = render_html(report, source_label="real", review_package=pkg)
    for token in (
        "Пакет для ручного решения", "KDEN/KBKF", "polymarket:1222343",
        "polymarket:1228414", "2026-08-04", "2026-10-22", "Рекомендация: проверить человеком",
        "RULES_VERIFIED",
    ):
        assert token in html, token
    assert "<script" not in html
    assert "url(" not in html
