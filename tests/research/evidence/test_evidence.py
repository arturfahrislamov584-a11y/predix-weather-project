"""Тесты локального сравнения версий текста правил (направление 04).

Покрывают: смену станции KBKF→KDEN, пробелы как форматирование (без ложного
изменения), отсутствующие значения как неизвестные, противоречащие фрагменты,
найденность каждого вывода в исходнике и отсутствие автоматической отметки
RULES_VERIFIED.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

from predix.research.evidence import compare_versions, extract_fields

REPO_ROOT = Path(__file__).resolve().parents[3]
DB = REPO_ROOT / "data" / "predix.db"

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


def _field_by(report, name):
    return next((c for c in report.changes if c.field == name), None)


def _fragments_exist(text, fields):
    for f in fields.values():
        if f.fragment is not None:
            assert f.fragment in text, f"fragment not found in source: {f.fragment!r}"


def test_station_switch_detected():
    report = compare_versions(OLD_TEXT, NEW_TEXT, old_label="KBKF", new_label="KDEN")
    change = _field_by(report, "station")
    assert change is not None
    assert change.kind == "semantic"
    assert change.old.value == "KBKF"
    assert change.new.value == "KDEN"


def test_whitespace_does_not_change_station():
    ws_text = " ".join(OLD_TEXT.split())
    report = compare_versions(OLD_TEXT, ws_text, old_label="a", new_label="a (пробелы)")
    station = _field_by(report, "station")
    assert station.kind == "formatting", station.kind
    assert station.old.value == station.new.value == "KBKF"
    # семантические изменения отсутствуют
    assert not report.semantic


def test_missing_value_stays_unknown():
    report = compare_versions(OLD_TEXT, "No station mentioned here. No resolution source either.",
                              old_label="old", new_label="empty")
    station = _field_by(report, "station")
    assert station.kind == "unknown"
    assert station.old.value == "KBKF"
    assert station.new.status == "unknown"
    assert report.unknown  # неизвестные поля попадают в очереди


def test_contradictory_fragments_flagged():
    conflict = OLD_TEXT + "\n\nThe market also references (KJFK) for correction purposes.\n"
    report = compare_versions(OLD_TEXT, conflict, old_label="old", new_label="conflict")
    station = _field_by(report, "station")
    assert station.kind == "review"
    review = [i for i in report.review_items if i.field == "station" and i.kind == "contradictory"]
    assert review, "противоречия должны попасть в ручное рассмотрение"
    assert review[0].side == "new"


def test_fragments_findable_in_source():
    for text in (OLD_TEXT, NEW_TEXT):
        fields = extract_fields(text)
        _fragments_exist(text, fields)


def test_positions_consistent():
    fields = extract_fields(OLD_TEXT)
    for f in fields.values():
        if f.status == "known":
            assert f.line is not None
            assert f.start is not None and f.end is not None
            assert f.end > f.start


def test_semantic_vs_formatting_separation():
    # одинаковый canonical, разный сырой текст → formatting
    ws_text = " ".join(OLD_TEXT.split())
    report = compare_versions(OLD_TEXT, ws_text)
    station = _field_by(report, "station")
    assert station.kind == "formatting"
    # разный canonical → semantic
    report = compare_versions(OLD_TEXT, NEW_TEXT)
    assert _field_by(report, "station").kind == "semantic"


def test_no_auto_rules_verified():
    report = compare_versions(OLD_TEXT, NEW_TEXT, old_label="a", new_label="b")
    text_out = report.text
    assert "RULES_VERIFIED" in text_out  # упоминается как «не проверено»
    assert "не присваивается автоматически" in text_out
    assert "REVIEW_REQUIRED" not in text_out
    # автоматического подтверждения нет — ни одного статуса проверки в результатах
    for f in extract_fields(OLD_TEXT).values():
        assert f.status in ("known", "unknown", "contradictory")


def test_denver_switch_real_data():
    """Денвер: реальные тексты из data/predix.db — KBKF→KDEN."""
    if not DB.exists():
        pytest.skip("база data/predix.db отсутствует (реальные данные)")
    uri = "file:" + str(DB.resolve()).replace("\\", "/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    # последний событие KDEN с KBKF и первое с KDEN (граница смены станции)
    rows = conn.execute(
        "SELECT event_id, description FROM events WHERE station_id='KDEN' ORDER BY end_at"
    ).fetchall()
    from predix.research.evidence import extract_fields as _ef
    marked = []
    for r in rows:
        st = _ef(r["description"])["station"]
        marked.append((r["event_id"], st.value if st.status == "known" else None))
    distinct = {v for _, v in marked}
    if len(distinct) < 2:
        pytest.skip("не найдена смена станции в реальных данных")
    # старый = последний событие с другой станцией, новый = первый событие с KDEN после него
    old_id = None
    for event_id, v in marked:
        if v != "KDEN":
            old_id = event_id
    new_id = None
    for event_id, v in marked:
        if v == "KDEN":
            new_id = event_id
            break
    assert old_id is not None and new_id is not None
    old_desc = dict((r["event_id"], r["description"]) for r in rows)[old_id]
    new_desc = dict((r["event_id"], r["description"]) for r in rows)[new_id]
    report = compare_versions(old_desc, new_desc, old_label=old_id, new_label=new_id)
    station = _field_by(report, "station")
    assert station.kind == "semantic"
    assert station.old.value == "KBKF"
    assert station.new.value == "KDEN"
    conn.close()


def test_new_station_recorded_in_detail():
    fields = extract_fields(NEW_TEXT)
    assert fields["station"].status == "known"
    assert fields["station"].value == "KDEN"
    assert fields["source"].value == "Aviation Weather Center"
    assert "whole °F" in fields["rounding"].value
