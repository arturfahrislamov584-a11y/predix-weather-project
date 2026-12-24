"""Тесты оценки вклада новых моделей в ансамбль (ensemble_eval).

Синтетическая БД: явно помечено в каждом тесте; реальная БД не используется.
"""
from __future__ import annotations

import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from predix.audit.timeutil import iso_utc  # noqa: E402
from predix.domain.calendar import settlement_day_bounds  # noqa: E402
from predix.models.mvp import archive_run  # noqa: E402
from predix.research.weather.ensemble_eval import (  # noqa: E402
    DEFAULT_TRAIN_LOOKBACK_DAYS,
    ENSEMBLES,
    _bootstrap_mean_ci,
    _ensemble_point,
    analyze_all,
    build_report_section,
    evaluate_station,
)

TZ = "America/New_York"
POINT = "40.7769,-73.874"


def _make_db(tmp_path: Path, *, days: int = 30, base: float = 50.0,
             model_bias: dict[str, float] | None = None,
             unit: str = "F"):
    """Синтетическая БД: события, исходы, факты и прогнозы 4 моделей.

    Факт: base + ((i % 7) - 3); прогноз-заготовка: base + (((i * 5) % 9) - 4),
    плюс постоянный сдвиг model_bias[model] — ряды моделей различаются и
    не равны факту, чтобы метрики вероятностей были ненулевыми.
    """
    model_bias = model_bias or {
        "ecmwf_ifs": 0.0, "gfs_global": 1.0,
        "ecmwf_aifs025_single": -1.0, "icon_global": 0.5,
    }
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = tmp_path / "test.db"
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE stations (station_id TEXT, latitude REAL, longitude REAL, timezone TEXT);
        CREATE TABLE events (event_id TEXT, station_id TEXT, end_at TEXT, closed INTEGER, slug TEXT);
        CREATE TABLE settlements (event_id TEXT, version INTEGER, status TEXT,
                                  official_winner_outcome_id TEXT);
        CREATE TABLE outcomes (event_id TEXT, outcome_id TEXT, label TEXT, lower TEXT, upper TEXT,
                               unit TEXT, sort_order INTEGER);
        CREATE TABLE daily_actuals (station_id TEXT, date TEXT, tmax_f TEXT);
        CREATE TABLE forecast_values (source TEXT, model TEXT, run_time TEXT, valid_time TEXT,
                                      point TEXT, variable TEXT, value TEXT, unit TEXT,
                                      horizon_hours REAL, ingested_at TEXT, raw_sha256 TEXT);
    """)
    conn.execute("INSERT INTO stations VALUES ('TST1', 40.7769, -73.874, ?)", (TZ,))
    start = date(2026, 11, 1)
    b = int(base)
    bounds = [(None, b - 1), (b, b), (b + 1, b + 1), (b + 2, b + 2), (b + 3, None)]
    for i in range(days):
        day = start + timedelta(days=i)
        event_id = f"ev{i:03d}"
        actual = base + ((i % 7) - 3)
        forecast_base = base + (((i * 5) % 9) - 4)
        conn.execute(
            "INSERT INTO events VALUES (?, 'TST1', ?, 1, ?)",
            (event_id, f"{day.isoformat()}T12:00:00Z", f"syn-op-{i}"),
        )
        actual_f = actual if unit == "F" else actual * 9.0 / 5.0 + 32.0
        conn.execute(
            "INSERT INTO daily_actuals VALUES ('TST1', ?, ?)",
            (day.isoformat(), str(actual_f)),
        )
        winner_idx = next(
            j for j, (lo, hi) in enumerate(bounds)
            if (lo is None or actual >= lo) and (hi is None or actual <= hi)
        )
        for j, (lo, hi) in enumerate(bounds):
            oid = f"{event_id}_o{j}"
            conn.execute(
                "INSERT INTO outcomes VALUES (?, ?, ?, ?, ?, ?, ?)",
                (event_id, oid, f"range {j}",
                 None if lo is None else str(lo), None if hi is None else str(hi),
                 unit, j),
            )
            if j == winner_idx:
                conn.execute(
                    "INSERT INTO settlements VALUES (?, 1, 'RESOLVED', ?)", (event_id, oid)
                )
        run_iso = iso_utc(archive_run(day, TZ, 12))
        start_utc, end_utc = settlement_day_bounds(day, TZ)
        hours = []
        h = start_utc
        while h < end_utc:
            hours.append(iso_utc(h))
            h += timedelta(hours=1)
        for model, bias in model_bias.items():
            value = forecast_base + bias
            value_f = value if unit == "F" else value * 9.0 / 5.0 + 32.0
            for vt in hours:
                conn.execute(
                    "INSERT INTO forecast_values (source, model, run_time, valid_time, point, "
                    "variable, value, unit, horizon_hours, ingested_at, raw_sha256) "
                    "VALUES ('open_meteo_single_runs', ?, ?, ?, ?, 'temperature_2m', ?, 'F', "
                    "NULL, '2026-12-01T00:00:00Z', 'sha')",
                    (model, run_iso, vt, POINT, str(value_f)),
                )
    conn.commit()
    return conn, start


def _fake_result(base_brier: float, all4_brier: float) -> dict:
    return {
        "ensembles": [
            {"key": "base", "label": "База", "models": ["a", "b"]},
            {"key": "all4", "label": "Все 4", "models": ["a", "b", "c", "d"]},
        ],
        "start": "2026-11-01", "end": "2026-12-21", "train_start": "2026-11-01",
        "min_train": 10, "run_hour": 12, "clip": 1e-6,
        "common_events": 5,
        "stations": [{"station_id": "TST1", "unit": "F", "n_common": 5}],
        "totals": {
            "base": {
                "n": 5, "brier": base_brier, "logloss": 2.3, "crps": 1.3,
                "mae_by_unit": {"F": {"n": 5, "mae_raw": 2.0, "mae_adj": 1.5}},
            },
            "all4": {
                "n": 5, "brier": all4_brier, "logloss": 2.35, "crps": 1.35,
                "mae_by_unit": {"F": {"n": 5, "mae_raw": 2.1, "mae_adj": 1.6}},
                "delta_vs_base": {
                    "brier": all4_brier - base_brier,
                    "logloss": 0.05, "crps": 0.05,
                },
            },
        },
    }


def test_ensemble_point_equal_weights():
    """Синтетика: равновзвешенное среднее точки ансамбля."""
    row = {"T": {"ecmwf_ifs": 50.0, "gfs_global": 52.0, "icon_global": 60.0}}
    assert _ensemble_point(row, ["ecmwf_ifs", "gfs_global"], 0.5) == 51.0
    assert _ensemble_point(
        row, ["ecmwf_ifs", "gfs_global", "icon_global"], 1 / 3
    ) == pytest.approx(54.0)


def test_evaluate_station_four_ensembles_common_events(tmp_path):
    """Синтетика: 4 ансамбля, общие события, метрики и Δ к базе."""
    conn, start = _make_db(tmp_path, days=30)
    r = evaluate_station(
        conn, station_id="TST1", timezone_name=TZ,
        start=start + timedelta(days=10), end=start + timedelta(days=29),
        min_train=10,
    )
    # 20 дней в окне; первые дни не попадают, пока не набралось min_train=10.
    assert r["n_common"] > 0
    assert r["n_common"] <= 19
    assert r["unit"] == "F"
    assert set(r["metrics"]) == {"base", "with_aifs", "with_icon", "all4"}
    for key, m in r["metrics"].items():
        assert m["n"] == r["n_common"]
        assert m["brier"] is not None and m["logloss"] is not None and m["crps"] is not None
        assert m["mae_raw"] is not None and m["mae_adj"] is not None
        assert m["mean_n_train"] >= 10

    res = analyze_all(
        conn, stations=["TST1"], start=start + timedelta(days=10),
        end=start + timedelta(days=29), min_train=10,
    )
    assert res["common_events"] == r["n_common"]
    assert "_results" not in res["stations"][0]
    assert "_common_ids" not in res["stations"][0]
    for key in ("with_aifs", "with_icon", "all4"):
        assert res["totals"][key]["delta_vs_base"]["brier"] is not None
    assert "delta_vs_base" not in res["totals"]["base"]


def test_common_events_intersection_excludes_missing_model_days(tmp_path):
    """Синтетика: пропуск модели в части дней сужает общие события для всех."""
    conn, start = _make_db(tmp_path, days=30)
    # Удалим AIFS на последних 5 днях окна — common должен сузиться до дней без пропуска.
    start_day = start + timedelta(days=10)
    for i in range(25, 30):
        day = start + timedelta(days=i)
        start_utc, end_utc = settlement_day_bounds(day, TZ)
        conn.execute(
            "DELETE FROM forecast_values WHERE model='ecmwf_aifs025_single' "
            "AND valid_time>=? AND valid_time<?",
            (iso_utc(start_utc), iso_utc(end_utc)),
        )
    conn.commit()
    r = evaluate_station(
        conn, station_id="TST1", timezone_name=TZ,
        start=start_day, end=start + timedelta(days=29), min_train=10,
    )
    m = r["metrics"]
    assert m["with_aifs"]["n"] == r["n_common"]
    # База дала бы больше событий, но сравнение идёт на общих — n одинаков.
    assert m["base"]["n"] == m["with_aifs"]["n"] == r["n_common"]


def test_report_section_contains_required_elements(tmp_path):
    """Синтетика: раздел отчёта содержит таблицы, все ансамбли и оговорку о весах."""
    conn, start = _make_db(tmp_path, days=30)
    res = analyze_all(
        conn, stations=["TST1"], start=start + timedelta(days=10),
        end=start + timedelta(days=29), min_train=10,
    )
    section = build_report_section(res)
    assert "## Вклад новых моделей в ансамбль" in section
    for label in ("База:", "С AIFS:", "С ICON:", "Все 4:"):
        assert label in section
    assert "50/50" in section  # продакшн-веса не менялись
    assert "MAE" in section and "Brier" in section and "Log loss" in section
    assert "Δ Brier к базе" in section


def test_report_section_when_base_is_best_and_small_sample():
    """Синтетика (без БД): если база лучше — отчёт честно это пишет."""
    section = build_report_section(_fake_result(0.80, 0.82))
    assert "По Brier лучшая — база" in section
    assert "новые ансамбли её не улучшили" in section
    assert "+0,020" in section
    assert "Выборка мала" in section


def test_report_section_no_common_events():
    """Синтетика (без БД): нет общих событий — явная оговорка, без падений."""
    res = _fake_result(0.80, 0.82)
    for t in res["totals"].values():
        t.update({"n": 0, "brier": None, "logloss": None, "crps": None})
        t.pop("delta_vs_base", None)
    res["common_events"] = 0
    res["stations"] = [{"station_id": "TST1", "unit": "F", "n_common": 0}]
    section = build_report_section(res)
    assert "Недостаточно общих событий для вывода." in section
    assert "Общих событий: **0**" in section


def test_celsius_station_mae_by_unit(tmp_path):
    """Синтетика: станция °C — MAE не смешивается с °F, отдельный блок mae_by_unit."""
    conn, start = _make_db(tmp_path, days=30, base=20.0, unit="C")
    res = analyze_all(
        conn, stations=["TST1"], start=start + timedelta(days=10),
        end=start + timedelta(days=29), min_train=10,
    )
    assert res["stations"][0]["unit"] == "C"
    assert set(res["totals"]["base"]["mae_by_unit"]) == {"C"}
    assert res["totals"]["base"]["mae_by_unit"]["C"]["n"] == res["totals"]["base"]["n"]


def test_ensembles_config_equal_weights():
    """Конфиг: 4 ансамбля с равными весами, без подбора и без правок продакшна."""
    keys = [e["key"] for e in ENSEMBLES]
    assert keys == ["base", "with_aifs", "with_icon", "all4"]
    assert ENSEMBLES[0]["models"] == ["ecmwf_ifs", "gfs_global"]
    assert "ecmwf_aifs025_single" in ENSEMBLES[1]["models"]
    assert "icon_global" in ENSEMBLES[2]["models"]
    assert len(ENSEMBLES[3]["models"]) == 4


def test_bootstrap_mean_ci_known_diffs():
    """Синтетика: bootstrap возвращает ДИ, долю улучшений и флаги значимости."""
    neg = _bootstrap_mean_ci([-0.1] * 40, n_boot=200, seed=1)
    assert neg["mean_delta"] == pytest.approx(-0.1)
    assert neg["ci_low"] <= neg["mean_delta"] <= neg["ci_high"]
    assert neg["share_improved"] == 1.0
    assert neg["significant_improvement"] is True
    assert neg["significant_worse"] is False

    noisy = _bootstrap_mean_ci([-0.1, 0.1] * 20, n_boot=200, seed=1)
    assert noisy["mean_delta"] == pytest.approx(0.0)
    assert noisy["ci_low"] < 0 < noisy["ci_high"]
    assert noisy["significant_improvement"] is False
    assert noisy["significant_worse"] is False

    pos = _bootstrap_mean_ci([0.05] * 30, n_boot=100, seed=1)
    assert pos["significant_worse"] is True
    assert pos["significant_improvement"] is False

    empty = _bootstrap_mean_ci([], n_boot=100, seed=1)
    assert empty["n"] == 0 and empty["mean_delta"] is None
    assert empty["significant_improvement"] is False

    # Детерминированность по seed.
    a = _bootstrap_mean_ci([-0.2, 0.1, -0.05, 0.03], n_boot=100, seed=7)
    b = _bootstrap_mean_ci([-0.2, 0.1, -0.05, 0.03], n_boot=100, seed=7)
    assert a == b


def test_analyze_all_stability_structure_and_train_start(tmp_path):
    """Синтетика: stability содержит bootstrap/блоки/станции; train_start = start − 73 дня."""
    conn, start = _make_db(tmp_path, days=30)
    window_start = start + timedelta(days=10)
    res = analyze_all(
        conn, stations=["TST1"], start=window_start,
        end=start + timedelta(days=29), min_train=10, n_boot=200, seed=42,
    )
    assert res["train_start"] == (
        window_start - timedelta(days=DEFAULT_TRAIN_LOOKBACK_DAYS)
    ).isoformat()
    st = res["stability"]
    assert st["n_events"] == res["common_events"] > 0
    assert set(st["bootstrap"]) == {"with_aifs", "with_icon", "all4"}
    for key, metrics in st["bootstrap"].items():
        for metric in ("brier", "logloss"):
            m = metrics[metric]
            assert m["n"] == res["common_events"]
            assert m["ci_low"] <= m["mean_delta"] <= m["ci_high"]
            assert 0.0 <= m["share_improved"] <= 1.0
            assert m["n_boot"] == 200
    blocks = st["blocks"]["blocks"]
    assert len(blocks) == 3
    assert sum(b["n"] for b in blocks) == res["common_events"]
    assert set(st["blocks"]["comparisons"]) == {"with_aifs", "with_icon", "all4"}
    by_st = st["by_station"]
    assert len(by_st["stations"]) == 1
    assert by_st["stations"][0]["n"] == res["common_events"]
    assert set(by_st["stations"][0]["comparisons"]) == {"with_aifs", "with_icon", "all4"}

    # Явный train_start уважается.
    res2 = analyze_all(
        conn, stations=["TST1"], start=window_start,
        end=start + timedelta(days=29), train_start=window_start,
        min_train=10, n_boot=100, seed=42,
    )
    assert res2["train_start"] == window_start.isoformat()
    assert res2["common_events"] <= res["common_events"]


def test_report_section_with_stability(tmp_path):
    """Синтетика: раздел отчёта содержит bootstrap, блоки и разрез по станциям."""
    conn, start = _make_db(tmp_path, days=30)
    res = analyze_all(
        conn, stations=["TST1"], start=start + timedelta(days=10),
        end=start + timedelta(days=29), min_train=10, n_boot=200, seed=42,
    )
    section = build_report_section(res)
    assert "### Устойчивость: bootstrap и блочное сравнение" in section
    assert "Доля Δ<0" in section
    assert "Вывод по bootstrap" in section
    assert "Блоки по Brier" in section and "Блоки по Log loss" in section
    assert "Δ Brier к базе по станциям" in section
    assert "Δ Log loss к базе по станциям" in section
    assert "Станций с улучшением" in section
    assert "Блоков с улучшением" in section
