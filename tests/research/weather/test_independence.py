"""Тесты проверки независимости прогнозов моделей."""
from __future__ import annotations

import sqlite3
import sys
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from predix.research.weather.independence import (
    build_pair_days,
    analyze_station,
    identical_series,
    expected_hours,
    pearson,
    pearson_reason,
    to_station_unit,
    ModelSeries,
)
from predix.audit.timeutil import iso_utc
from predix.models.mvp import archive_run, eve_cutoff

TZ = "America/New_York"
DAY = date(2026, 11, 15)
START_UTC = datetime(2026, 11, 15, 5, 0, tzinfo=timezone.utc)  # граница дня UTC
EXPECTED_HOURS = 24
POINT = "40.7769,-73.874"
RUN_TIME = "2026-11-14T12:00:00Z"


def _valid_hours():
    return [iso_utc(START_UTC + timedelta(hours=k)) for k in range(EXPECTED_HOURS)]


def _make_db(tmp_path: Path, value_by_model=None, actual_f="55.0",
             met_model_identical=False):
    """Временная БД с моделью ecmwf_ifs, gfs_global (и мет_model3 для теста большего числа моделей)."""
    db = tmp_path / "test.db"
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE stations (station_id TEXT, latitude REAL, longitude REAL, timezone TEXT);
        CREATE TABLE outcomes (event_id TEXT, outcome_id TEXT, unit TEXT);
        CREATE TABLE events (event_id TEXT, station_id TEXT);
        CREATE TABLE daily_actuals (station_id TEXT, date TEXT, tmax_f TEXT);
        CREATE TABLE forecast_values (source TEXT, model TEXT, run_time TEXT, valid_time TEXT,
                                      point TEXT, variable TEXT, value TEXT, unit TEXT,
                                      horizon_hours REAL, ingested_at TEXT, raw_sha256 TEXT);
    """)
    conn.execute(
        "INSERT INTO stations VALUES ('TST1', 40.7769, -73.874, 'America/New_York')"
    )
    conn.execute("INSERT INTO outcomes VALUES ('ev1', 'o1', 'F')")
    conn.execute("INSERT INTO events VALUES ('ev1', 'TST1')")
    if actual_f is not None:
        conn.execute(
            "INSERT INTO daily_actuals VALUES ('TST1', '2026-11-15', ?)", (actual_f,)
        )
    value_by_model = value_by_model or {"ecmwf_ifs": 50.0, "gfs_global": 60.0}
    for model, base in value_by_model.items():
        for k, valid in enumerate(_valid_hours()):
            value = base + (k % 5)
            conn.execute(
                "INSERT INTO forecast_values (source, model, run_time, valid_time, point, variable, value, unit, horizon_hours, ingested_at, raw_sha256) "
                "VALUES ('open_meteo_single_runs', ?, ?, ?, ?, 'temperature_2m', ?, 'F', NULL, ?, 'sha')",
                (model, RUN_TIME, valid, POINT, str(value), "2026-11-14T13:00:00Z"),
            )
    conn.commit()
    return conn


# --------------------------------------------------------------------------
# Тесты чистых функций
# --------------------------------------------------------------------------
def test_to_station_unit_c():
    assert to_station_unit(32.0, "C") == pytest.approx(0.0)
    assert to_station_unit(212.0, "C") == pytest.approx(100.0)
    assert to_station_unit(42.0, "F") == pytest.approx(42.0)


def test_pearson_zero_variance():
    assert pearson([1.0, 1.0, 1.0], [1.0, 2.0, 3.0]) is None
    assert pearson_reason([1.0, 1.0, 1.0], [1.0, 2.0, 3.0]) == "нулевая дисперсия ошибок первой модели"
    assert pearson_reason([1.0, 2.0, 3.0], [1.0, 1.0, 1.0]) == "нулевая дисперсия ошибок второй модели"


def test_pearson_insufficient_points():
    assert pearson([1.0], [1.0]) is None
    assert pearson_reason([1.0], [1.0]) == "менее двух общих точек для корреляции"


def test_pearson_identical():
    assert pearson([1, 2, 3, 4], [1, 2, 3, 4]) == pytest.approx(1.0)


def test_identical_series_requires_same_hours_and_values():
    a = ModelSeries("m1", times=["t1", "t2"], values=[1.0, 2.0], expected_hours=2)
    b = ModelSeries("m2", times=["t1", "t2"], values=[1.0, 2.0], expected_hours=2)
    assert identical_series(a, b) is True
    b2 = ModelSeries("m2", times=["t1", "t2"], values=[1.0, 2.1], expected_hours=2)
    assert identical_series(a, b2) is False
    a2 = ModelSeries("m1", times=["t1", "t2"], values=[1.0, 2.0], expected_hours=3)
    assert identical_series(a2, b) is False


def test_incomplete_series_not_complete():
    s = ModelSeries("m", times=["t1", "t2"], values=[1.0, 2.0], expected_hours=24)
    assert not s.complete


# --------------------------------------------------------------------------
# Тесты по временной БД
# --------------------------------------------------------------------------
def test_expected_hours_23_24_25():
    assert expected_hours(date(2026, 11, 15), "UTC") == 24
    # 2026-11-01 — DST в America/New_York: перевод назад -> 25 часов
    assert expected_hours(date(2026, 11, 1), "America/New_York") == 25
    # 2026-03-08 — перевод вперёд -> 23 часа
    assert expected_hours(date(2026, 3, 8), "America/New_York") == 23


def test_analyze_station_two_models_differ(tmp_path):
    conn = _make_db(tmp_path, {"ecmwf_ifs": 50.0, "gfs_global": 60.0})
    r = analyze_station(
        conn, station_id="TST1", tz_name=TZ,
        models=["ecmwf_ifs", "gfs_global"],
        start=DAY, end=DAY,
    )
    assert r["station_id"] == "TST1"
    assert r["days_total"] == 1
    assert r["unit"] == "F"
    assert r["matched_days"] == 1
    ps = r["pair_summaries"][0]
    assert ps["m0"] == "ecmwf_ifs" and ps["m1"] == "gfs_global"
    assert ps["identical_share"] == 0.0  # разные ряды
    assert ps["max_diff_mean"] == pytest.approx(10.0, abs=0.01)
    assert ps["error_corr_overall"] is None  # только одна точка — корреляции нет
    assert ps["pearson_reason"] == "менее двух общих точек для корреляции"


def test_identical_series_share(tmp_path):
    conn = _make_db(tmp_path, {"ecmwf_ifs": 50.0, "gfs_global": 50.0})
    r = analyze_station(
        conn, station_id="TST1", tz_name=TZ,
        models=["ecmwf_ifs", "gfs_global"],
        start=DAY, end=DAY,
    )
    ps = r["pair_summaries"][0]
    assert ps["identical_share"] == 1.0
    assert ps["max_diff_mean"] == 0.0
    assert ps["max_only_equal_days"] == 1


def test_incomplete_day_missing(tmp_path):
    """Неполные сутки — неполный ряд модели, отсутствует полный совпадение."""
    db = tmp_path / "test.db"
    conn = _make_db(tmp_path)
    # Удалим последние 4 значения gfs_global — неполные сутки
    conn.execute(
        "DELETE FROM forecast_values WHERE model='gfs_global' AND valid_time >= ?",
        (iso_utc(START_UTC + timedelta(hours=20)),),
    )
    conn.commit()
    r = analyze_station(
        conn, station_id="TST1", tz_name=TZ,
        models=["ecmwf_ifs", "gfs_global"],
        start=DAY, end=DAY,
    )
    assert r["matched_days"] == 0
    assert r["coverage"]["gfs_global"]["missing"] == 1
    assert r["coverage"]["ecmwf_ifs"]["missing"] == 0


def test_mixed_unit_station_celsius(tmp_path):
    """Смешанные °C и °F: station_unit берётся из outcomes, конвертация единообразна."""
    conn = _make_db(tmp_path)
    conn.execute("UPDATE outcomes SET unit='C'")
    conn.commit()
    r = analyze_station(
        conn, station_id="TST1", tz_name=TZ,
        models=["ecmwf_ifs", "gfs_global"],
        start=DAY, end=DAY,
    )
    assert r["unit"] == "C"
    ps = r["pair_summaries"][0]
    # max моделей в °C: 52°F -> 11°C и 62°F -> 16.67°C; разница ~5.6°C
    assert ps["max_diff_mean"] == pytest.approx(50.0 * 5.0 / 9.0 / (5.0 / 9.0) / 10 * 10 / 10, rel=0.5)  # доп. проверка
    assert ps["max_diff_mean"] == pytest.approx(10.0 * 5.0 / 9.0, abs=0.01)


def test_no_actuals(tmp_path):
    conn = _make_db(tmp_path, actual_f=None)
    r = analyze_station(
        conn, station_id="TST1", tz_name=TZ,
        models=["ecmwf_ifs", "gfs_global"],
        start=DAY, end=DAY,
    )
    assert r["actual_missing_days"] == 1
    ps = r["pair_summaries"][0]
    assert ps["n_common_errors"] == 0
    assert ps["error_corr_overall"] is None


def test_unknown_station(tmp_path):
    conn = _make_db(tmp_path)
    r = analyze_station(
        conn, station_id="NOPE", tz_name=TZ,
        models=["ecmwf_ifs", "gfs_global"],
        start=DAY, end=DAY,
    )
    assert r.get("error") == "станция не найдена"


def test_three_models_are_supported(tmp_path):
    """Третий модель реализован без изменения алгоритма (третий выпуск)."""
    conn = _make_db(tmp_path)
    # Добавим третью модель с идентичными значениям к первой
    valid_hours = _valid_hours()
    for k, valid in enumerate(valid_hours):
        value = 50.0 + (k % 5)
        conn.execute(
            "INSERT INTO forecast_values (source, model, run_time, valid_time, point, variable, value, unit, horizon_hours, ingested_at, raw_sha256) "
            "VALUES ('open_meteo_single_runs', 'met_model3', ?, ?, ?, 'temperature_2m', ?, 'F', NULL, ?, 'sha')",
            (RUN_TIME, valid, POINT, str(value), "2026-11-14T13:00:00Z"),
        )
    conn.commit()
    r = analyze_station(
        conn, station_id="TST1", tz_name=TZ,
        models=["ecmwf_ifs", "gfs_global", "met_model3"],
        start=DAY, end=DAY,
    )
    # 3 модели → 3 пары (ecmwf_ifs↔gfs_global, ecmwf_ifs↔met_model3, gfs_global↔met_model3)
    assert len(r["pair_summaries"]) == 3
    ps = [p for p in r["pair_summaries"] if p["m0"] == "ecmwf_ifs" and p["m1"] == "met_model3"][0]
    assert ps["identical_share"] == 1.0  # третья копия первой
    ps2 = [p for p in r["pair_summaries"] if p["m0"] == "gfs_global" and p["m1"] == "met_model3"][0]
    assert ps2["identical_share"] == 0.0


def test_three_models_pair_counts_independent_of_third(tmp_path):
    """Синтетика: неполная третья модель не обнуляет пару двух полных моделей."""
    conn = _make_db(tmp_path, {"ecmwf_ifs": 50.0, "gfs_global": 60.0, "met_model3": 50.0})
    conn.execute(
        "DELETE FROM forecast_values WHERE model='met_model3' AND valid_time >= ?",
        (iso_utc(START_UTC + timedelta(hours=20)),),
    )
    conn.commit()
    r = analyze_station(
        conn, station_id="TST1", tz_name=TZ,
        models=["ecmwf_ifs", "gfs_global", "met_model3"],
        start=DAY, end=DAY,
    )
    by_pair = {f"{p['m0']}|{p['m1']}": p for p in r["pair_summaries"]}
    assert r["matched_days"] == 0  # не все три модели полны
    assert by_pair["ecmwf_ifs|gfs_global"]["matched_days"] == 1
    assert by_pair["ecmwf_ifs|gfs_global"]["identical_share"] == 0.0
    assert by_pair["ecmwf_ifs|met_model3"]["matched_days"] == 0
    assert by_pair["ecmwf_ifs|met_model3"]["identical_share"] is None
    assert r["coverage"]["met_model3"]["missing"] == 1
    assert r["coverage"]["ecmwf_ifs"]["complete"] == 1


def test_three_models_analyze_all_and_report(tmp_path):
    """Синтетика: analyze_all и build_report корректно показывают 3 модели и 3 пары."""
    from predix.research.weather.independence import analyze_all
    from predix.research.weather.__main__ import build_report

    conn = _make_db(tmp_path, {"ecmwf_ifs": 50.0, "gfs_global": 60.0, "met_model3": 50.0})
    models = ["ecmwf_ifs", "gfs_global", "met_model3"]
    res = analyze_all(conn, stations=["TST1"], models=models, start=DAY, end=DAY)
    assert set(res["pair_totals"]) == {
        "ecmwf_ifs|gfs_global", "ecmwf_ifs|met_model3", "gfs_global|met_model3",
    }
    assert res["pair_totals"]["ecmwf_ifs|met_model3"]["identical_days"] == 1
    assert res["pair_totals"]["ecmwf_ifs|met_model3"]["matched_days_total"] == 1
    assert res["pair_totals"]["gfs_global|met_model3"]["identical_days"] == 0
    assert res["pair_totals"]["gfs_global|met_model3"]["matched_days_total"] == 1
    assert res["available_models"] == ["ecmwf_ifs", "gfs_global", "met_model3"]

    report = build_report(res, "test.db", "test", demo=False)
    assert "Модели: ecmwf_ifs, gfs_global, met_model3." in report
    assert "Моделей больше двух" in report
    assert "менее трёх моделей" not in report
    for pair in ("ecmwf_ifs↔gfs_global", "ecmwf_ifs↔met_model3", "gfs_global↔met_model3"):
        assert f"TST1 · {pair}" in report


def test_missing_requested_model_is_warned(tmp_path):
    """Синтетика: запрошенная, но отсутствующая в БД модель — предупреждение, пары пусты."""
    from predix.research.weather.independence import analyze_all
    from predix.research.weather.__main__ import build_report

    conn = _make_db(tmp_path)
    res = analyze_all(
        conn, stations=["TST1"], models=["ecmwf_ifs", "gfs_global", "era5"],
        start=DAY, end=DAY,
    )
    assert res["available_models"] == ["ecmwf_ifs", "gfs_global"]
    assert res["pair_totals"]["ecmwf_ifs|era5"]["matched_days_total"] == 0
    assert res["pair_totals"]["ecmwf_ifs|era5"]["identical_share"] is None
    report = build_report(res, "test.db", "test", demo=False)
    assert "Модели в источнике (forecast_values): ecmwf_ifs, gfs_global." in report
    assert "нет рядов" in report and "era5" in report
