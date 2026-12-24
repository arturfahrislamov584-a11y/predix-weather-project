"""Тесты измерения качества (пропущенные изменения, ложные тревоги) и экрана."""
from __future__ import annotations

from predix.research.evidence.benchmark import run_benchmark, default_cases
from predix.research.evidence.compare import compare_versions
from predix.research.evidence.screen import render_html

OLD_TEXT = (
    "This market will resolve to the temperature range that contains the highest temperature recorded "
    "by NOAA at the Buckley Space Force Base Station in degrees Fahrenheit on 22 Oct '26.\n\n"
    "The resolution source for this market will be information from NOAA, specifically the highest reading "
    "under the \"Temp\" column for all times on this day, available here: "
    "https://www.weather.gov/wrh/timeseries?site=kbkf\n\n"
    "This market will resolve once the first data point for the following date has been published "
    "on the resolution source, or by 11:59 PM ET on the day following the observation date.\n\n"
    "The resolution source for this market measures temperatures to whole degrees Fahrenheit (eg, 21°F)."
)

NEW_TEXT = (
    "This market will resolve to the temperature range that contains the highest temperature reported at "
    "Denver International Airport (KDEN) on 23 Oct '26.\n\n"
    "The qualifying value is the highest temperature reported in the hourly temperature remark of any "
    "routine (METAR) observation for Denver International Airport (KDEN) on that date, in tenths of a degree "
    "Celsius as reported.\n\n"
    "Each market in this event states its range in whole degrees Fahrenheit. The qualifying value is converted "
    "using °F = °C × 9/5 + 32 and rounded to the nearest whole degree, with a value ending in exactly half "
    "rounded up to the next higher whole degree.\n\n"
    "An observation counts if its time stamp, converted to the station's local time (including any daylight-saving "
    "shift in effect), falls on the observation date.\n\n"
    "The resolution source for this market will be the routine observations for Denver International Airport "
    "(KDEN) published here:\n"
    "https://aviationweather.gov/api/data/metar?ids=KDEN&format=raw&date=2026-10-24T06:00:00Z&hours=27"
)


def test_benchmark_zero_missed_and_false_alarms():
    report = run_benchmark()
    assert report.total_missed == 0, [c for c in report.cases if c.missed]
    assert report.total_false_alarms == 0, [c for c in report.cases if c.false_alarms]
    assert report.total_review_misses == 0
    assert report.passed_cases == report.total_cases
    assert report.accuracy == 1.0


def test_benchmark_reports_per_case_detail():
    report = run_benchmark()
    names = {c.case.name for c in report.cases}
    assert names == {
        "switch-denver-synthetic",
        "whitespace-only",
        "contradiction-station",
        "missing-values",
        "same-text",
    }
    switch = next(c for c in report.cases if c.case.name == "switch-denver-synthetic")
    assert set(switch.detected_semantic) == {
        "station", "source", "units", "rounding", "day_boundary", "conditions",
    }
    ws = next(c for c in report.cases if c.case.name == "whitespace-only")
    assert ws.detected_semantic == []
    conflict = next(c for c in report.cases if c.case.name == "contradiction-station")
    assert conflict.review_items_count >= 1
    missing = next(c for c in report.cases if c.case.name == "missing-values")
    assert missing.review_items_count >= 5


def test_default_cases_are_self_contained():
    """Кейсы бенчмарка не требуют реальных данных."""
    cases = default_cases()
    assert all(isinstance(c.old_text, str) and isinstance(c.new_text, str) for c in cases)
    for c in cases:
        assert c.expected_semantic <= c.expected_semantic  # noqa: sanity
        for f in c.expected_semantic:
            assert f in ("station", "source", "units", "rounding", "day_boundary", "conditions")


def test_screen_html_contains_all_sections():
    report = compare_versions(OLD_TEXT, NEW_TEXT, old_label="old", new_label="new")
    html = render_html(report, source_label="synthetic")
    assert html.startswith("<!DOCTYPE html>")
    assert "</html>" in html
    for label in ("Сравнение версий правил", "Изменения", "ручного рассмотрения",
                  "Семантическое изменение", "RULES_VERIFIED"):
        assert label in html
    # содержимое утечек (реальный фрагмент можно найти в HTML)
    assert "KBKF" in html
    assert "KDEN" in html


def test_screen_escapes_fragments():
    report = compare_versions(
        "<script>alert(1)</script> Station (KBKF).",
        "<b>Station (KDEN).</b>",
        old_label="x", new_label="y",
    )
    html = render_html(report, source_label="synthetic")
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "<b>Station" not in html
    assert "&lt;b&gt;Station" in html


def test_screen_no_external_assets():
    report = compare_versions(OLD_TEXT, NEW_TEXT, old_label="old", new_label="new")
    html = render_html(report, source_label="synthetic")
    # внешние ресурсы/скрипты/шрифты отсутствуют; URL в тексте (фрагменты) допустимы
    for token in ("<script src", "<script>", "<link", "@import", "<img", "<iframe", "<video", "<audio", "url("):
        assert token not in html
