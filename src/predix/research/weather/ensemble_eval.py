"""Вклад новых моделей в ансамбль (исследовательская оценка, методика MVP).

Walk-forward оценка на общих событиях по методике ``evaluate_mvp`` из
``src/predix/models/mvp.py``:

- для события D берётся ``archive_run(D, tz, run_hour)`` и daily max каждой
  модели внутри локальных расчётных суток (``forecast_daily_max``);
- точка ансамбля — равновзвешенное среднее daily max (веса 1/N, не подбираются);
- поправка на bias и эмпирическое распределение ошибок — по прошлым событиям
  с датой строго раньше D−1 (walk-forward, минимум ``min_train`` событий);
- вероятности диапазонов — по округлённым half-up сценариям ``point + ошибка``;
- метрики: Brier (multi-class), log loss (clip 1e-6), CRPS, MAE точки
  (сырой и с поправкой). MAE суммируется только внутри одной единицы (°F/°C).

Сравнение ведётся на общих событиях: пересечение событий, для которых все
сравниваемые ансамбли дали результат. Продакшн-веса ансамбля в mvp.py (50/50)
не меняются. БД открывается только для чтения (SQLite URI mode=ro).
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sqlite3
import statistics
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from predix.audit.timeutil import iso_utc  # noqa: E402
from predix.models.mvp import (  # noqa: E402
    CLIP,
    _f_to_c,
    archive_run,
    brier_multiclass,
    crps_empirical,
    event_defs,
    forecast_daily_max,
    load_daily_actuals,
    load_outcomes,
    log_loss,
    outcome_probabilities_from_values,
    station_outcome_unit,
    station_point,
)
from predix.research.weather.independence import load_stations  # noqa: E402

BASE_KEY = "base"

# Как в error_window.py / reports/eval/mvp_report.md: обучение ошибок начинается
# за 73 дня до начала окна оценки (для 2026-11-01 это 2026-08-20).
DEFAULT_TRAIN_LOOKBACK_DAYS = 73
DEFAULT_N_BOOT = 2000
DEFAULT_SEED = 20261224
DEFAULT_ALPHA = 0.05
DEFAULT_N_BLOCKS = 3

# Равные веса внутри каждого ансамбля; продакшн-веса 50/50 не затрагиваются.
ENSEMBLES = [
    {
        "key": "base",
        "label": "База: ecmwf_ifs + gfs_global (50/50)",
        "models": ["ecmwf_ifs", "gfs_global"],
    },
    {
        "key": "with_aifs",
        "label": "С AIFS: ecmwf_ifs + gfs_global + ecmwf_aifs025_single (1/3)",
        "models": ["ecmwf_ifs", "gfs_global", "ecmwf_aifs025_single"],
    },
    {
        "key": "with_icon",
        "label": "С ICON: ecmwf_ifs + gfs_global + icon_global (1/3)",
        "models": ["ecmwf_ifs", "gfs_global", "icon_global"],
    },
    {
        "key": "all4",
        "label": "Все 4: ecmwf_ifs + gfs_global + ecmwf_aifs025_single + icon_global (1/4)",
        "models": [
            "ecmwf_ifs", "gfs_global", "ecmwf_aifs025_single", "icon_global",
        ],
    },
]


class _RegistryShim:
    """Минимальная обёртка для функций mvp.py, которым нужен registry.conn."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn


def _ensemble_point(row: dict, models: list[str], weight: float) -> float:
    return sum(weight * row["T"][m] for m in models)


def _event_rows(
    shim: _RegistryShim,
    *,
    station_id: str,
    timezone_name: str,
    models: list[str],
    start: date,
    end: date,
    train_start: date,
    run_hour: int,
) -> dict:
    unit = station_outcome_unit(shim, station_id)
    actuals = load_daily_actuals(shim, station_id)
    if unit == "C":
        actuals = {d: _f_to_c(v) for d, v in actuals.items()}
    point = station_point(shim, station_id)
    events = event_defs(
        shim, station_id=station_id, start=train_start, end=end,
        timezone_name=timezone_name,
    )
    rows: list[dict] = []
    skipped = {"no_outcomes": 0, "no_winner": 0}
    for ev in events:
        outcomes = load_outcomes(shim, ev["event_id"])
        if not outcomes:
            skipped["no_outcomes"] += 1
            continue
        winner_idx = next(
            (i for i, o in enumerate(outcomes) if o["outcome_id"] == ev["winner"]), None
        )
        if winner_idx is None:
            skipped["no_winner"] += 1
            continue
        day = ev["day"]
        run_iso = iso_utc(archive_run(day, timezone_name, run_hour))
        T: dict[str, float | None] = {}
        for m in models:
            value = forecast_daily_max(
                shim, model=m, run_time=run_iso, day=day,
                tz_name=timezone_name, point=point,
            )
            if unit == "C" and value is not None:
                value = _f_to_c(value)
            T[m] = value
        rows.append(
            {
                "event_id": ev["event_id"],
                "day": day,
                "is_test": day >= start,
                "winner_idx": winner_idx,
                "outcomes": outcomes,
                "Y": actuals.get(day),
                "T": T,
                "run_time": run_iso,
            }
        )
    return {
        "unit": unit,
        "rows": rows,
        "skipped": skipped,
    }


def _metrics(items: list[dict]) -> dict:
    """Метрики ансамбля на наборе событий (items содержат поля результата)."""
    if not items:
        return {
            "n": 0,
            "brier": None,
            "logloss": None,
            "crps": None,
            "mae_raw": None,
            "mae_adj": None,
            "rmse_raw": None,
            "bias_correction_mean": None,
            "mean_n_train": None,
            "zero_prob_winners": 0,
        }
    errs_raw = [it["point_raw"] - it["Y"] for it in items]
    errs_adj = [it["point_adj"] - it["Y"] for it in items]
    return {
        "n": len(items),
        "brier": statistics.fmean(it["brier"] for it in items),
        "logloss": statistics.fmean(it["logloss"] for it in items),
        "crps": statistics.fmean(it["crps"] for it in items),
        "mae_raw": statistics.fmean(abs(e) for e in errs_raw),
        "mae_adj": statistics.fmean(abs(e) for e in errs_adj),
        "rmse_raw": math.sqrt(statistics.fmean(e * e for e in errs_raw)),
        "bias_correction_mean": statistics.fmean(it["bias"] for it in items),
        "mean_n_train": statistics.fmean(it["n_train"] for it in items),
        "zero_prob_winners": sum(
            1 for it in items if it["probs"][it["winner_idx"]] == 0
        ),
    }


def evaluate_station(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    timezone_name: str,
    start: date,
    end: date,
    ensembles: list[dict] | None = None,
    train_start: date | None = None,
    min_train: int = 10,
    run_hour: int = 12,
    clip: float = CLIP,
) -> dict:
    """Walk-forward оценка ансамблей для одной станции на общих событиях."""
    ensembles = ensembles or ENSEMBLES
    if train_start is None:
        effective_train_start = start - timedelta(days=DEFAULT_TRAIN_LOOKBACK_DAYS)
    else:
        effective_train_start = train_start
    shim = _RegistryShim(conn)
    models_union = sorted({m for e in ensembles for m in e["models"]})
    built = _event_rows(
        shim, station_id=station_id, timezone_name=timezone_name,
        models=models_union, start=start, end=end,
        train_start=effective_train_start, run_hour=run_hour,
    )
    rows = built["rows"]
    unit = built["unit"]

    results: dict[str, dict[str, dict]] = {e["key"]: {} for e in ensembles}
    for i, row in enumerate(rows):
        if not row["is_test"] or row["Y"] is None:
            continue
        day = row["day"]
        cutoff_day = day - timedelta(days=1)
        prev = [r for r in rows[:i] if r["day"] < cutoff_day]
        for ens in ensembles:
            models = ens["models"]
            if any(row["T"].get(m) is None for m in models):
                continue
            train = [
                r for r in prev
                if r["Y"] is not None and all(r["T"].get(m) is not None for m in models)
            ]
            if len(train) < min_train:
                continue
            weight = 1.0 / len(models)
            train_points = [_ensemble_point(r, models, weight) for r in train]
            errors = [r["Y"] - p for r, p in zip(train, train_points)]
            point_raw = _ensemble_point(row, models, weight)
            mean_e = statistics.fmean(errors)
            scenarios = [point_raw + e for e in errors]
            probs = outcome_probabilities_from_values(scenarios, row["outcomes"])
            results[ens["key"]][row["event_id"]] = {
                "event_id": row["event_id"],
                "day": day.isoformat(),
                "n_train": len(train),
                "point_raw": point_raw,
                "point_adj": point_raw + mean_e,
                "bias": mean_e,
                "probs": probs,
                "brier": brier_multiclass(probs, row["winner_idx"]),
                "logloss": log_loss(probs, row["winner_idx"], clip),
                "crps": crps_empirical(scenarios, row["Y"]),
                "Y": row["Y"],
                "winner_idx": row["winner_idx"],
            }

    if ensembles:
        common_ids = set.intersection(*(set(results[e["key"]]) for e in ensembles))
    else:
        common_ids = set()
    common_sorted = sorted(common_ids, key=lambda eid: (results[ensembles[0]["key"]][eid]["day"], eid))
    station_metrics = {}
    for ens in ensembles:
        key = ens["key"]
        station_metrics[key] = _metrics([results[key][eid] for eid in common_sorted])

    test_rows = [r for r in rows if r["is_test"]]
    days = [results[ensembles[0]["key"]][eid]["day"] for eid in common_sorted] if common_sorted and ensembles else []
    return {
        "station_id": station_id,
        "timezone": timezone_name,
        "unit": unit,
        "events_in_window": len(test_rows),
        "events_with_actual": sum(1 for r in test_rows if r["Y"] is not None),
        "n_common": len(common_sorted),
        "common_from": min(days) if days else None,
        "common_to": max(days) if days else None,
        "metrics": station_metrics,
        "skipped": built["skipped"],
        "_results": results,
        "_common_ids": common_sorted,
    }


def _pooled_totals(per_station: list[dict], ensembles: list[dict]) -> dict:
    totals: dict[str, dict] = {}
    for ens in ensembles:
        key = ens["key"]
        items_all = []
        by_unit: dict[str, list[dict]] = {}
        for st in per_station:
            unit = st["unit"]
            for eid in st["_common_ids"]:
                item = st["_results"][key][eid]
                items_all.append(item)
                by_unit.setdefault(unit, []).append(item)
        agg = _metrics(items_all)
        agg["n_stations"] = sum(
            1 for st in per_station if st["metrics"][key]["n"] > 0
        )
        agg["mae_by_unit"] = {
            u: {
                "n": len(items),
                "mae_raw": _metrics(items)["mae_raw"],
                "mae_adj": _metrics(items)["mae_adj"],
                "rmse_raw": _metrics(items)["rmse_raw"],
                "bias_correction_mean": _metrics(items)["bias_correction_mean"],
            }
            for u, items in sorted(by_unit.items())
        }
        totals[key] = agg
    base = totals.get(BASE_KEY)
    if base:
        for ens in ensembles:
            key = ens["key"]
            if key == BASE_KEY:
                continue
            totals[key]["delta_vs_base"] = {
                "brier": (
                    totals[key]["brier"] - base["brier"]
                    if totals[key]["brier"] is not None and base["brier"] is not None
                    else None
                ),
                "logloss": (
                    totals[key]["logloss"] - base["logloss"]
                    if totals[key]["logloss"] is not None and base["logloss"] is not None
                    else None
                ),
                "crps": (
                    totals[key]["crps"] - base["crps"]
                    if totals[key]["crps"] is not None and base["crps"] is not None
                    else None
                ),
            }
    return totals


def _bootstrap_mean_ci(
    diffs: list[float], *,
    n_boot: int = DEFAULT_N_BOOT,
    seed: int = DEFAULT_SEED,
    alpha: float = DEFAULT_ALPHA,
) -> dict:
    """Перцентильный bootstrap среднего парных разниц (alt − база).

    Отрицательное значение — альтернатива лучше базы. Значимое улучшение:
    верхняя граница 95% ДИ строго ниже нуля.
    """
    n = len(diffs)
    if n == 0:
        return {
            "n": 0, "mean_delta": None, "ci_low": None, "ci_high": None,
            "share_improved": None, "significant_improvement": False,
            "significant_worse": False, "n_boot": n_boot, "seed": seed, "alpha": alpha,
        }
    mean_delta = statistics.fmean(diffs)
    rng = random.Random(seed)
    means = []
    for _ in range(n_boot):
        means.append(sum(rng.choices(diffs, k=n)) / n)
    means.sort()
    lo_idx = max(0, int(alpha / 2 * n_boot))
    hi_idx = min(n_boot - 1, int((1 - alpha / 2) * n_boot))
    ci_low, ci_high = means[lo_idx], means[hi_idx]
    share = sum(1 for m in means if m < 0) / n_boot
    return {
        "n": n,
        "mean_delta": mean_delta,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "share_improved": share,
        "significant_improvement": ci_high < 0,
        "significant_worse": ci_low > 0,
        "n_boot": n_boot,
        "seed": seed,
        "alpha": alpha,
    }


def _block_deltas(paired: list[dict], ensembles: list[dict], n_blocks: int = DEFAULT_N_BLOCKS) -> dict:
    """Блочное сравнение: n_blocks равных по числу событий блоков по датам."""
    comps = [e["key"] for e in ensembles if e["key"] != BASE_KEY]
    if len(paired) < n_blocks or not comps:
        return {"n_blocks": n_blocks, "n_events": len(paired), "blocks": [], "comparisons": {}}
    size = len(paired) // n_blocks
    blocks = []
    for b in range(n_blocks):
        chunk = paired[b * size : (b + 1) * size] if b < n_blocks - 1 else paired[b * size :]
        row = {
            "from": chunk[0]["day"], "to": chunk[-1]["day"], "n": len(chunk),
            "comparisons": {},
        }
        for key in comps:
            base_b = statistics.fmean(p["items"][BASE_KEY]["brier"] for p in chunk)
            alt_b = statistics.fmean(p["items"][key]["brier"] for p in chunk)
            base_ll = statistics.fmean(p["items"][BASE_KEY]["logloss"] for p in chunk)
            alt_ll = statistics.fmean(p["items"][key]["logloss"] for p in chunk)
            row["comparisons"][key] = {
                "base_brier": base_b, "alt_brier": alt_b, "delta_brier": alt_b - base_b,
                "base_logloss": base_ll, "alt_logloss": alt_ll,
                "delta_logloss": alt_ll - base_ll,
            }
        blocks.append(row)
    comparisons = {}
    for key in comps:
        comparisons[key] = {
            "better_blocks_brier": sum(
                1 for b in blocks if b["comparisons"][key]["delta_brier"] < 0
            ),
            "better_blocks_logloss": sum(
                1 for b in blocks if b["comparisons"][key]["delta_logloss"] < 0
            ),
        }
    return {
        "n_blocks": n_blocks, "n_events": len(paired), "blocks": blocks,
        "comparisons": comparisons,
    }


def _station_deltas(paired: list[dict], ensembles: list[dict]) -> dict:
    """Разрез по станциям: средние Δ Brier / Δ log loss к базе на общих событиях."""
    comps = [e["key"] for e in ensembles if e["key"] != BASE_KEY]
    by_station: dict[str, list[dict]] = {}
    for p in paired:
        by_station.setdefault(p["station_id"], []).append(p)
    rows = []
    for sid in sorted(by_station):
        items = by_station[sid]
        row = {
            "station_id": sid,
            "unit": items[0]["unit"],
            "n": len(items),
            "base": {
                "brier": statistics.fmean(p["items"][BASE_KEY]["brier"] for p in items),
                "logloss": statistics.fmean(p["items"][BASE_KEY]["logloss"] for p in items),
            },
            "comparisons": {},
        }
        for key in comps:
            row["comparisons"][key] = {
                "delta_brier": statistics.fmean(
                    p["items"][key]["brier"] - p["items"][BASE_KEY]["brier"] for p in items
                ),
                "delta_logloss": statistics.fmean(
                    p["items"][key]["logloss"] - p["items"][BASE_KEY]["logloss"] for p in items
                ),
            }
        rows.append(row)
    comparisons = {}
    for key in comps:
        comparisons[key] = {
            "better_stations_brier": sum(
                1 for r in rows if r["comparisons"][key]["delta_brier"] < 0
            ),
            "better_stations_logloss": sum(
                1 for r in rows if r["comparisons"][key]["delta_logloss"] < 0
            ),
            "n_stations": len(rows),
        }
    return {"stations": rows, "comparisons": comparisons}


def analyze_all(
    conn: sqlite3.Connection,
    *,
    stations: list[str] | None = None,
    ensembles: list[dict] | None = None,
    start: date,
    end: date,
    train_start: date | None = None,
    min_train: int = 10,
    run_hour: int = 12,
    clip: float = CLIP,
    n_boot: int = DEFAULT_N_BOOT,
    seed: int = DEFAULT_SEED,
    alpha: float = DEFAULT_ALPHA,
    n_blocks: int = DEFAULT_N_BLOCKS,
) -> dict:
    ensembles = ensembles or ENSEMBLES
    if train_start is None:
        effective_train_start = start - timedelta(days=DEFAULT_TRAIN_LOOKBACK_DAYS)
    else:
        effective_train_start = train_start
    station_rows = load_stations(conn)
    if stations:
        wanted = set(stations)
        station_rows = [(s, z) for s, z in station_rows if s in wanted]
    per_station = []
    for sid, tz in station_rows:
        per_station.append(
            evaluate_station(
                conn, station_id=sid, timezone_name=tz,
                start=start, end=end, ensembles=ensembles,
                train_start=effective_train_start, min_train=min_train,
                run_hour=run_hour, clip=clip,
            )
        )
    totals = _pooled_totals(per_station, ensembles)

    # Парные события (общие для всех ансамблей) для bootstrap / блоков / станций.
    paired: list[dict] = []
    for st in per_station:
        for eid in st["_common_ids"]:
            paired.append(
                {
                    "station_id": st["station_id"],
                    "unit": st["unit"],
                    "day": st["_results"][BASE_KEY][eid]["day"],
                    "event_id": eid,
                    "items": {e["key"]: st["_results"][e["key"]][eid] for e in ensembles},
                }
            )
    paired.sort(key=lambda r: (r["day"], r["station_id"], r["event_id"]))
    comps = [e for e in ensembles if e["key"] != BASE_KEY]
    bootstrap: dict[str, dict] = {}
    for ens in comps:
        key = ens["key"]
        bootstrap[key] = {}
        for metric in ("brier", "logloss"):
            diffs = [
                p["items"][key][metric] - p["items"][BASE_KEY][metric] for p in paired
            ]
            bootstrap[key][metric] = _bootstrap_mean_ci(
                diffs, n_boot=n_boot, seed=seed, alpha=alpha,
            )
    stability = {
        "n_events": len(paired),
        "n_boot": n_boot,
        "seed": seed,
        "alpha": alpha,
        "bootstrap": bootstrap,
        "blocks": _block_deltas(paired, ensembles, n_blocks=n_blocks),
        "by_station": _station_deltas(paired, ensembles),
    }

    stations_summary = [
        {k: v for k, v in st.items() if not k.startswith("_")}
        for st in per_station
    ]
    return {
        "ensembles": [
            {"key": e["key"], "label": e["label"], "models": e["models"]}
            for e in ensembles
        ],
        "start": start.isoformat(),
        "end": end.isoformat(),
        "train_start": effective_train_start.isoformat(),
        "min_train": min_train,
        "run_hour": run_hour,
        "clip": clip,
        "common_events": sum(st["n_common"] for st in per_station),
        "stations": stations_summary,
        "totals": totals,
        "stability": stability,
    }


def _fmt(x, places: int = 3) -> str:
    if x is None:
        return "—"
    return f"{x:.{places}f}".replace(".", ",").replace("-", "−")


def _fmt_signed(x, places: int = 3) -> str:
    if x is None:
        return "—"
    s = f"{x:+.{places}f}".replace(".", ",")
    return s.replace("+", "+").replace("-", "−")


def build_report_section(result: dict) -> str:
    """Markdown-раздел для отчёта независимости (вставляется в README.md)."""
    ensembles = result["ensembles"]
    totals = result["totals"]
    units = sorted(
        {u for t in totals.values() for u in (t.get("mae_by_unit") or {}).keys()}
    )
    lines = [
        "## Вклад новых моделей в ансамбль (исследование, методика MVP)",
        "",
        "Walk-forward оценка на общих событиях (пересечение событий, где все "
        "сравниваемые ансамбли дали результат). Точка ансамбля — равновзвешенное "
        "среднее daily_max моделей; поправка на bias и эмпирическое распределение "
        "ошибок — по прошлым событиям строго до D−2 (минимум "
        f"{result['min_train']} событий); вероятности диапазонов — по округлённым "
        "half-up сценариям point + ошибка; log loss с отсечкой p ≥ 1e-06. "
        "Продакшн-веса 50/50 в `src/predix/models/mvp.py` НЕ менялись.",
        "",
        f"Период оценки: {result['start']} — {result['end']}; обучение ошибок с "
        f"{result['train_start']} (общий старт для всех ансамблей); выпуск "
        f"archive_run, run_hour={result['run_hour']}. "
        f"Общих событий: **{result['common_events']}**; "
        f"станций с оценкой: {sum(1 for s in result['stations'] if s['n_common'] > 0)} "
        f"из {len(result['stations'])}.",
        "",
        "| Ансамбль | n | Brier | Log loss | CRPS | Δ Brier к базе | Δ Log loss к базе |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for ens in ensembles:
        t = totals.get(ens["key"], {})
        delta = t.get("delta_vs_base") or {}
        lines.append(
            f"| {ens['label']} | {t.get('n', 0)} | {_fmt(t.get('brier'))} | "
            f"{_fmt(t.get('logloss'))} | {_fmt(t.get('crps'))} | "
            f"{_fmt_signed(delta.get('brier'))} | {_fmt_signed(delta.get('logloss'))} |"
        )
    unit_names = {"F": "°F", "C": "°C"}
    if units:
        lines += ["", "MAE точечного прогноза (по единицам станций, pooled внутри единицы):", ""]
        header = "| Ансамбль |"
        sep = "|---|"
        for u in units:
            u_name = unit_names.get(u, u)
            header += f" MAE сырой, {u_name} | MAE с поправкой, {u_name} | n, {u_name} |"
            sep += "---:|---:|---:|"
        lines += [header, sep]
        for ens in ensembles:
            t = totals.get(ens["key"], {})
            by_u = t.get("mae_by_unit") or {}
            row = f"| {ens['label']} |"
            for u in units:
                mu = by_u.get(u) or {}
                row += (
                    f" {_fmt(mu.get('mae_raw'), 2)} | "
                    f"{_fmt(mu.get('mae_adj'), 2)} | {mu.get('n', 0)} |"
                )
            lines.append(row)
    lines.append("")
    # Короткий вывод по фактическим числам (без подгонки).
    base = totals.get(BASE_KEY) or {}
    best_key = None
    best_val = None
    for ens in ensembles:
        val = totals.get(ens["key"], {}).get("brier")
        if val is not None and (best_val is None or val < best_val):
            best_val = val
            best_key = ens["key"]
    if best_key is not None and base.get("brier") is not None:
        best_ens = next(e for e in ensembles if e["key"] == best_key)
        if best_key == BASE_KEY:
            others = [
                (ens, totals.get(ens["key"], {}).get("brier"))
                for ens in ensembles
                if ens["key"] != BASE_KEY and totals.get(ens["key"], {}).get("brier") is not None
            ]
            tail = ""
            if others:
                ens_o, val_o = min(others, key=lambda x: x[1])
                tail = (
                    f"; ближайший новый — «{ens_o['label']}»: {_fmt(val_o)} "
                    f"(Δ {_fmt_signed(val_o - base['brier'])})"
                )
            lines.append(
                f"По Brier лучшая — база: {_fmt(base['brier'])}; новые ансамбли её не "
                f"улучшили{tail}. Выборка мала: это ориентир, а не статистически значимое "
                "доказательство."
            )
        else:
            db = best_val - base["brier"]
            lines.append(
                f"По Brier лучший — «{best_ens['label']}»: {_fmt(best_val)} против "
                f"{_fmt(base['brier'])} у базы (Δ {_fmt_signed(db)}); "
                "знак Δ: отрицательный — лучше базы. Выборка мала: это ориентир, а не "
                "статистически значимое доказательство превосходства."
            )
    else:
        lines.append("Недостаточно общих событий для вывода.")
    stability = result.get("stability") or {}
    boot = stability.get("bootstrap") or {}
    comps = [e for e in ensembles if e["key"] != BASE_KEY]
    short = {"with_aifs": "с AIFS", "with_icon": "с ICON", "all4": "все 4"}

    def _cname(key: str) -> str:
        return short.get(key, key)

    if boot and comps:
        alpha = stability.get("alpha", DEFAULT_ALPHA)
        lines += [
            "",
            "### Устойчивость: bootstrap и блочное сравнение",
            "",
            f"Парные разницы alt − база на {stability.get('n_events', result.get('common_events', 0))} "
            f"общих событиях; bootstrap {stability.get('n_boot', 0)} ресэмплов событий с "
            f"возвращением (seed={stability.get('seed')}), перцентильный "
            f"{int(round((1 - alpha) * 100))}% ДИ; Δ < 0 — альтернатива лучше базы. "
            "Поправка на множественные сравнения не делалась.",
            "",
            "| Сравнение с базой | n | Δ Brier | 95% ДИ Δ Brier | Доля Δ<0 | Δ Log loss | 95% ДИ Δ Log loss | Доля Δ<0 |",
            "|---|---:|---:|---|---:|---:|---|---:|",
        ]
        for ens in comps:
            key = ens["key"]
            bb = (boot.get(key) or {}).get("brier") or {}
            bl = (boot.get(key) or {}).get("logloss") or {}
            lines.append(
                f"| {_cname(key)} | {bb.get('n', 0)} | "
                f"{_fmt_signed(bb.get('mean_delta'), 4)} | "
                f"{_fmt(bb.get('ci_low'), 4)} … {_fmt(bb.get('ci_high'), 4)} | "
                f"{_fmt(bb.get('share_improved'), 3)} | "
                f"{_fmt_signed(bl.get('mean_delta'), 4)} | "
                f"{_fmt(bl.get('ci_low'), 4)} … {_fmt(bl.get('ci_high'), 4)} | "
                f"{_fmt(bl.get('share_improved'), 3)} |"
            )
        verdict = []
        for metric, mname in (("brier", "Brier"), ("logloss", "log loss")):
            sig = [
                _cname(e["key"]) for e in comps
                if ((boot.get(e["key"]) or {}).get(metric) or {}).get("significant_improvement")
            ]
            worse = [
                _cname(e["key"]) for e in comps
                if ((boot.get(e["key"]) or {}).get(metric) or {}).get("significant_worse")
            ]
            seg = []
            if sig:
                seg.append("значимое улучшение — " + ", ".join(sig))
            if worse:
                seg.append("значимое ухудшение — " + ", ".join(worse))
            if not seg:
                seg.append("значимых отличий нет (95% ДИ включает 0 у всех сравнений)")
            verdict.append(f"{mname}: " + "; ".join(seg))
        lines += ["", "Вывод по bootstrap (95% ДИ на парных разницах): " + "; ".join(verdict) + "."]

    blocks_info = stability.get("blocks") or {}
    blocks = blocks_info.get("blocks") or []
    if blocks and comps:
        for metric, mtitle in (("brier", "Brier"), ("logloss", "Log loss")):
            lines += [
                "",
                f"Блоки по {mtitle} (равные по числу событий, по датам):",
                "",
                f"| Блок | Период | n | База | " + " | ".join(f"Δ {_cname(e['key'])}" for e in comps) + " |",
                "|---|---|---:|---:|" + "---:|" * len(comps),
            ]
            for i, blk in enumerate(blocks):
                base_val = blk["comparisons"][comps[0]["key"]][f"base_{metric}"]
                deltas = " | ".join(
                    _fmt_signed(blk["comparisons"][e["key"]][f"delta_{metric}"], 3) for e in comps
                )
                lines.append(
                    f"| {i + 1} | {blk['from']} … {blk['to']} | {blk['n']} | "
                    f"{_fmt(base_val)} | {deltas} |"
                )
        block_line = []
        for e in comps:
            c = (blocks_info.get("comparisons") or {}).get(e["key"], {})
            block_line.append(
                f"{_cname(e['key'])}: Brier {c.get('better_blocks_brier', 0)}/{len(blocks)}, "
                f"log loss {c.get('better_blocks_logloss', 0)}/{len(blocks)}"
            )
        lines += ["", "Блоков с улучшением (Δ < 0): " + "; ".join(block_line) + "."]

    by_station = stability.get("by_station") or {}
    station_rows = by_station.get("stations") or []
    if station_rows and comps:
        for metric, mtitle in (("brier", "Brier"), ("logloss", "Log loss")):
            lines += [
                "",
                f"Δ {mtitle} к базе по станциям (среднее на общих событиях станции):",
                "",
                f"| Станция | n | База {mtitle} | " + " | ".join(f"Δ {_cname(e['key'])}" for e in comps) + " |",
                "|---|---:|---:|" + "---:|" * len(comps),
            ]
            for r in station_rows:
                base_val = r["base"][metric]
                deltas = " | ".join(
                    _fmt_signed(r["comparisons"][e["key"]][f"delta_{metric}"], 3) for e in comps
                )
                lines.append(f"| {r['station_id']} | {r['n']} | {_fmt(base_val)} | {deltas} |")
        st_line = []
        for e in comps:
            c = (by_station.get("comparisons") or {}).get(e["key"], {})
            st_line.append(
                f"{_cname(e['key'])}: Brier {c.get('better_stations_brier', 0)}/{c.get('n_stations', 0)}, "
                f"log loss {c.get('better_stations_logloss', 0)}/{c.get('n_stations', 0)}"
            )
        lines += ["", "Станций с улучшением (Δ < 0): " + "; ".join(st_line) + "."]

    lines += [
        "",
        "Ограничения этого раздела:",
        "- Все выпуски — архивная реконструкция (`archive_run`, 12 UTC); "
        "своевременность не проверяется (`recorded_by_cutoff` = 0).",
        f"- Обучение ошибок — с {result['train_start']} (единый train_start для всех "
        "ансамблей, 73 дня до начала окна, как в reports/eval/mvp_report.md); для "
        "станций/моделей без рядов раньше обучение фактически начинается с первой "
        "доступной даты.",
        "- Равные веса фиксированы, не подбирались; продакшн-веса ансамбля 50/50 "
        "и модель mvp.py не изменялись.",
        "- MAE суммируется только внутри единицы измерения (нельзя смешивать °F и °C).",
        f"- min_train = {result['min_train']}: первые дни окна не попадают в общие "
        "события, пока не наберётся история ошибок.",
        "- Bootstrap: перцентильный ДИ на парных разницах по событиям; события не "
        "независимы между станциями/днями, поправка на множественные сравнения не "
        "делалась; блочное сравнение — ориентир на стабильность знака, не "
        "статистический тест.",
    ]
    return "\n".join(lines)


def write_json(result: dict, path: Path) -> None:
    path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Вклад новых моделей в ансамбль (методика MVP, Weather research)"
    )
    parser.add_argument("--db", default="data/predix.db", help="путь к БД (только чтение)")
    parser.add_argument("--start", default="2026-11-01", help="начало периода оценка YYYY-MM-DD")
    parser.add_argument("--end", default="2026-12-21", help="конец периода YYYY-MM-DD")
    parser.add_argument("--train-start", default=None,
                        help="старт обучения ошибок (default: start − 73 дня)")
    parser.add_argument("--min-train", type=int, default=10, help="минимум прошлых событий (default: 10)")
    parser.add_argument("--run-hour", type=int, default=12, help="run_hour для archive_run (default: 12)")
    parser.add_argument("--n-boot", type=int, default=DEFAULT_N_BOOT, help="число bootstrap-ресэмплов (default: 2000)")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="seed bootstrap (default: 20261224)")
    parser.add_argument("--n-blocks", type=int, default=DEFAULT_N_BLOCKS, help="число блоков (default: 3)")
    parser.add_argument("--stations", nargs="+", default=None, help="ограничить станции")
    parser.add_argument("--json-out", default=None, help="путь для JSON-сводки")
    args = parser.parse_args(argv)

    db_path = Path(args.db).resolve()
    if not db_path.exists():
        print(f"Диагностика: база не найдена: {db_path}", file=sys.stderr)
        return 2
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    result = analyze_all(
        conn,
        stations=args.stations,
        start=date.fromisoformat(args.start),
        end=date.fromisoformat(args.end),
        train_start=date.fromisoformat(args.train_start) if args.train_start else None,
        min_train=args.min_train,
        run_hour=args.run_hour,
        n_boot=args.n_boot,
        seed=args.seed,
        n_blocks=args.n_blocks,
    )
    print(build_report_section(result))
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        write_json(result, out)
        print(f"\nJSON записан: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
