"""Тесты очереди событий и неоднозначных правил (реальная база, read-only).

Числа — фактические результаты прогона 2026-12-24 после исправления извлечения
кода станции из URL (site=/ids= — полный код ICAO, без префикса K):
1921 событие, 80 неоднозначных (4.16%), противоречий станции 0.
Если база отсутствует — тесты пропускаются (как и в test_evidence.py).
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from predix.research.health.core import open_readonly
from predix.research.evidence.fields import extract_station
from predix.research.evidence.queue import (
    AMBIGUOUS_RULES,
    build_queue,
    render_queue_text,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DB = REPO_ROOT / "data" / "predix.db"

# Фактические числа прогона 2026-12-24 после исправления K-префикса.
TOTAL_EVENTS = 1921
AMBIGUOUS_TOTAL = 80   # только KDEN: KBKF (station-mismatch)
CONTRADICTIONS = 0     # реальных конфликтов станции в базе нет
MISMATCHES = 80        # KDEN: KBKF 80
UNKNOWN_FIELDS = 0


def _open():
    if not DB.exists():
        pytest.skip("база data/predix.db отсутствует (реальные данные)")
    return open_readonly(DB)


def _queue():
    conn = _open()
    try:
        return build_queue(conn)
    finally:
        conn.close()


def test_queue_real_counts():
    q = _queue()
    assert q.total == TOTAL_EVENTS
    assert q.ambiguous_count == AMBIGUOUS_TOTAL
    assert abs(q.ambiguous_share - AMBIGUOUS_TOTAL / TOTAL_EVENTS) < 1e-9
    assert q.ambiguous_share * 100 == pytest.approx(4.16, abs=0.01)


def test_queue_manual_rule_list():
    """Ручной список неоднозначных правил измерим и совпадает с прогоном."""
    q = _queue()
    keys = {r.key for r in q.rules}
    assert keys == {k for k, _, _ in AMBIGUOUS_RULES}
    by_key = {r.key: r for r in q.rules}
    assert by_key["station-contradictory"].count == CONTRADICTIONS
    assert by_key["station-mismatch"].count == MISMATCHES
    assert by_key["unknown-field"].count == UNKNOWN_FIELDS
    # доли
    assert by_key["station-contradictory"].share == 0.0
    assert by_key["station-mismatch"].share * 100 == pytest.approx(4.16, abs=0.01)
    # у каждого правила есть описание (ручное определение причины)
    assert all(r.description.strip() for r in q.rules)


def test_queue_per_station_breakdown():
    q = _queue()
    stations = {s.station_id: s for s in q.stations}
    assert stations["NZWN"].contradictions == 0
    assert stations["RJTT"].contradictions == 0
    assert stations["NZWN"].ambiguous == 0
    assert stations["RJTT"].ambiguous == 0
    assert stations["KDEN"].mismatches == 80
    assert stations["KDEN"].total == 145
    assert stations["KLGA"].total == 700
    assert stations["KLGA"].ambiguous == 0
    # сумма неоднозначных по станциям = общая очередь
    assert sum(s.ambiguous for s in q.stations) == q.ambiguous_count


def test_queue_no_real_contradictions():
    """После исправления K-префикса реальных противоречий станции в базе нет."""
    q = _queue()
    assert q.contradiction_case is None
    assert not [i for i in q.items if "station-contradictory" in i.reasons]
    # вся очередь — расхождения «станция в правилах ≠ станция профиля»
    assert all(i.reasons == ["station-mismatch"] for i in q.items)
    assert {i.station_id for i in q.items} == {"KDEN"}
    assert {i.extracted_station for i in q.items} == {"KBKF"}


def test_queue_readonly_no_writes():
    """База открывается только для чтения (URI mode=ro)."""
    conn = _open()
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE _probe(x)")
    finally:
        conn.close()


def test_queue_text_renders():
    q = _queue()
    text = render_queue_text(q)
    assert "1921" in text
    assert "80" in text
    assert "4.16%" in text
    assert "KBKF" in text
    assert "RULES_VERIFIED" not in text  # статусы не присваиваются


def test_url_param_station_has_no_k_prefix():
    """Код станции из URL (site=/ids=) — полный ICAO, префикс K не добавляется."""
    # ids=NZWN (авиационная сводка) и (NZWN) в тексте — один и тот же код
    text = (
        "Temperature at Wellington Intl Airport (NZWN).\n"
        "Source: https://aviationweather.gov/api/data/metar?ids=NZWN&format=raw&hours=30"
    )
    st = extract_station(text)
    assert st.status == "known"
    assert st.value == "NZWN"
    assert "KNZWN" not in st.detail.get("seen", [])

    # site=klga в URL и (KLGA) в тексте
    text2 = (
        "Temperature at LaGuardia (KLGA).\n"
        "Source: https://www.weather.gov/wrh/timeseries?site=klga"
    )
    st2 = extract_station(text2)
    assert st2.status == "known"
    assert st2.value == "KLGA"

    # site=kbkf в URL → KBKF (как в старых правилах Денвера)
    text3 = "Source: https://www.weather.gov/wrh/timeseries?site=kbkf"
    st3 = extract_station(text3)
    assert st3.status == "known"
    assert st3.value == "KBKF"

    # 3-буквенный код США (site=den) → KDEN
    text4 = "Source: https://example.gov/?site=den"
    st4 = extract_station(text4)
    assert st4.status == "known"
    assert st4.value == "KDEN"


def test_real_contradiction_still_detected():
    """Настоящий конфликт станций (разные коды) по-прежнему в ручном рассмотрении."""
    text = (
        "Temperature at Wellington Intl Airport (NZWN).\n"
        "Fallback source: https://aviationweather.gov/api/data/metar?ids=KDEN&format=raw"
    )
    st = extract_station(text)
    assert st.status == "contradictory"
    assert set(st.detail["distinct"]) == {"NZWN", "KDEN"}


def test_screen_includes_queue_and_zero_contradictions():
    report_q = _queue()
    from predix.research.evidence.compare import compare_versions
    from predix.research.evidence.screen import render_html

    report = compare_versions(
        "Station (KBKF).", "Station (KDEN).",
        old_label="old", new_label="new",
        old_source="test", new_source="test",
    )
    html = render_html(report, source_label="real", queue=report_q)
    for token in ("Очередь событий", "Ручной список неоднозначных правил",
                  "1921", "80", "4.16%", "Противоречий станции в базе нет", "KBKF"):
        assert token in html
    assert "<script" not in html
    assert "url(" not in html
