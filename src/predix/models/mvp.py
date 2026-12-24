from __future__ import annotations

import json
import math
import statistics
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from ..audit.timeutil import iso_utc, parse_utc
from ..domain.calendar import settlement_day_bounds
from ..storage.registry import Registry

CLIP = 1e-6
FORECAST_SOURCE = "open_meteo_single_runs"


# --------------------------------------------------------------------------
# загрузка данных из реестра
# --------------------------------------------------------------------------
def round_half_up(x: float) -> int:
    """Округление непрерывного сценария до опубликованного целого °F (допущение)."""
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def load_daily_actuals(registry: Registry, station_id: str) -> dict[date, float]:
    rows = registry.conn.execute(
        "SELECT date, tmax_f FROM daily_actuals WHERE station_id=?", (station_id,)
    ).fetchall()
    return {date.fromisoformat(r["date"]): float(r["tmax_f"]) for r in rows}


def _doy(d: date) -> int:
    return int(d.strftime("%j"))


def doy_distance(a: date, b: date) -> int:
    diff = abs(_doy(a) - _doy(b))
    return min(diff, 365 - diff) if diff <= 365 else 0


def climatology_sample(
    actuals: dict[date, float], day: date, half_window: int = 15
) -> list[float]:
    """Сэмпл прошлых суточных максимумов в окне ±half_window дней от day (только прошлое)."""
    return [v for d, v in actuals.items() if d < day and doy_distance(d, day) <= half_window]


def eve_cutoff(day: date, tz_name: str) -> datetime:
    return datetime.combine(day - timedelta(days=1), datetime.min.time(), ZoneInfo(tz_name)).replace(
        hour=12
    ).astimezone(timezone.utc)


def archive_run(day: date, tz_name: str, run_hour: int) -> datetime:
    """Архивный прокси по номинальному выпуску. Фактическая публикация неизвестна."""
    cutoff = eve_cutoff(day, tz_name)
    run = cutoff.replace(hour=run_hour, minute=0)
    return run if run < cutoff else run - timedelta(days=1)


def forecast_daily_max(
    registry: Registry, *, model: str, run_time: str, day: date, tz_name: str,
    point: str | None = None, available_by: datetime | None = None,
) -> float | None:
    """Максимум по часовым шагам выпуска внутри локальных расчётных суток day."""
    start_utc, end_utc = settlement_day_bounds(day, tz_name)
    sql = (
        "SELECT valid_time, value FROM forecast_values WHERE model=? AND run_time=? AND variable='temperature_2m' "
        "AND valid_time>=? AND valid_time<?"
    )
    params: list = [model, run_time, iso_utc(start_utc), iso_utc(end_utc)]
    if point is not None:
        sql += " AND point=?"
        params.append(point)
    if available_by is not None:
        sql += " AND run_time<=? AND ingested_at<=?"
        params.extend([iso_utc(available_by)] * 2)
    rows = registry.conn.execute(sql, params).fetchall()
    hours = int((end_utc - start_utc).total_seconds() / 3600)
    if len({r["valid_time"] for r in rows}) != hours:
        return None
    vals = [float(r["value"]) for r in rows]
    return max(vals) if vals else None


def station_point(registry: Registry, station_id: str) -> str | None:
    row = registry.conn.execute(
        "SELECT latitude, longitude FROM stations WHERE station_id=?", (station_id,)
    ).fetchone()
    if row is None:
        return None
    return f"{row['latitude']},{row['longitude']}"


def load_outcomes(registry: Registry, event_id: str) -> list[dict]:
    rows = registry.conn.execute(
        "SELECT outcome_id, label, lower, upper, unit FROM outcomes WHERE event_id=? ORDER BY sort_order",
        (event_id,),
    ).fetchall()
    out = []
    for r in rows:
        lo = int(Decimal(r["lower"])) if r["lower"] not in (None, "") else None
        hi = int(Decimal(r["upper"])) if r["upper"] not in (None, "") else None
        out.append({
            "outcome_id": r["outcome_id"], "label": r["label"], "lower": lo, "upper": hi,
            "unit": (str(r["unit"]).upper() if r["unit"] else "F"),
        })
    return out


def station_outcome_unit(registry: Registry, station_id: str) -> str:
    """Единица диапазонов станции (°F/°C) по первой записи outcomes."""
    row = registry.conn.execute(
        "SELECT o.unit AS unit FROM outcomes o JOIN events e ON e.event_id=o.event_id "
        "WHERE e.station_id=? AND o.unit IS NOT NULL AND o.unit<>'' LIMIT 1",
        (station_id,),
    ).fetchone()
    return str(row["unit"]).upper() if row is not None and row["unit"] else "F"


def _f_to_c(v: float) -> float:
    return (v - 32.0) * 5.0 / 9.0


def event_defs(
    registry: Registry, *, station_id: str, start: date, end: date, timezone_name: str
) -> list[dict]:
    tz = ZoneInfo(timezone_name)
    rows = registry.conn.execute(
        """
        SELECT e.event_id, e.end_at, e.slug, s.official_winner_outcome_id AS winner
        FROM events e
        JOIN settlements s ON s.event_id = e.event_id AND s.version = 1
        WHERE e.station_id=? AND e.closed=1 AND s.status='RESOLVED'
        ORDER BY e.end_at
        """,
        (station_id,),
    ).fetchall()
    out = []
    for r in rows:
        end_dt = parse_utc(r["end_at"])
        if end_dt is None:
            continue
        day = end_dt.date()  # дата события Polymarket = endDate (UTC); для UTC+13 местный день +1
        if start <= day <= end:
            out.append(
                {"event_id": r["event_id"], "day": day, "winner": r["winner"], "slug": r["slug"]}
            )
    return out


# --------------------------------------------------------------------------
# вероятности и метрики
# --------------------------------------------------------------------------
def outcome_probabilities_from_values(
    values: list[float], outcomes: list[dict], *, round_to_int: bool = True
) -> list[float]:
    ints = [round_half_up(v) for v in values] if round_to_int else values
    k = len(ints)
    probs: list[float] = []
    for o in outcomes:
        lo, hi = o["lower"], o["upper"]
        count = sum(1 for v in ints if (lo is None or v >= lo) and (hi is None or v <= hi))
        probs.append(count / k if k else 0.0)
    return probs


def brier_multiclass(probs: list[float], winner_idx: int) -> float:
    return sum((p - (1.0 if i == winner_idx else 0.0)) ** 2 for i, p in enumerate(probs))


def log_loss(probs: list[float], winner_idx: int, clip: float = CLIP) -> float:
    return -math.log(max(probs[winner_idx], clip))


def crps_empirical(scenarios: list[float], y: float) -> float:
    n = len(scenarios)
    term1 = sum(abs(s - y) for s in scenarios) / n
    pair = 0.0
    for i in range(n):
        si = scenarios[i]
        for j in range(i + 1, n):
            pair += abs(si - scenarios[j])
    return term1 - pair / (n * n)


def _nwp_block(
    point: float, errors: list[float], outcomes: list[dict], y: float, winner_idx: int,
    clip: float = CLIP,
) -> dict:
    """Блок оценок одной NWP-модели: сценарии point + прошлые ошибки."""
    scenarios = [point + e for e in errors]
    probs = outcome_probabilities_from_values(scenarios, outcomes)
    mean_e = statistics.fmean(errors)
    return {
        "n_train": len(errors),
        "point_raw": point,
        "point_adj": point + mean_e,
        "bias": mean_e,
        "probs": probs,
        "brier": brier_multiclass(probs, winner_idx),
        "logloss": log_loss(probs, winner_idx, clip),
        "crps": crps_empirical(scenarios, y),
    }


def _mean(values) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def calibration_bins(pairs: list[tuple[float, float]]) -> list[dict]:
    edges = [(0.0, 0.1), (0.1, 0.3), (0.3, 0.6), (0.6, 0.9), (0.9, 1.0001)]
    out = []
    for lo, hi in edges:
        sel = [(p, y) for p, y in pairs if lo <= p < hi]
        out.append(
            {
                "bin": f"{lo:.1f}–{min(hi, 1.0):.1f}",
                "n": len(sel),
                "mean_p": _mean([p for p, _ in sel]),
                "freq": _mean([y for _, y in sel]),
            }
        )
    return out


def _calibration_pairs(items: list[dict], model_key: str, winner_getter) -> list[tuple[float, float]]:
    pairs = []
    for r in items:
        item = r.get(model_key)
        if not item:
            continue
        w = winner_getter(r)
        for k, p in enumerate(item["probs"]):
            pairs.append((p, 1.0 if k == w else 0.0))
    return pairs


# --------------------------------------------------------------------------
# протокол оценки MVP (walk-forward)
# --------------------------------------------------------------------------
def evaluate_mvp(
    registry: Registry,
    *,
    station_id: str,
    timezone_name: str,
    start: date,
    end: date,
    train_start: date | None = None,
    model: str = "ecmwf_ifs",
    second_model: str | None = None,
    run_hour: int = 12,
    clim_half_window: int = 15,
    min_train: int = 10,
    clip: float = CLIP,
    error_days: int | None = None,
) -> dict:
    if error_days is not None and error_days < 1:
        raise ValueError("error_days must be positive")
    actuals = load_daily_actuals(registry, station_id)
    unit = station_outcome_unit(registry, station_id)
    if unit == "C":
        actuals = {d: _f_to_c(v) for d, v in actuals.items()}
    point = station_point(registry, station_id)
    effective_train_start = train_start or start
    events = event_defs(
        registry, station_id=station_id, start=effective_train_start, end=end,
        timezone_name=timezone_name,
    )

    rows: list[dict] = []
    skipped = {"no_outcomes": 0, "no_winner": 0}
    for ev in events:
        outcomes = load_outcomes(registry, ev["event_id"])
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
        run_dt = archive_run(day, timezone_name, run_hour)
        run_iso = iso_utc(run_dt)
        T = forecast_daily_max(
            registry, model=model, run_time=run_iso, day=day, tz_name=timezone_name, point=point
        )
        T2 = (
            forecast_daily_max(
                registry, model=second_model, run_time=run_iso, day=day, tz_name=timezone_name,
                point=point,
            )
            if second_model
            else None
        )
        # Historical backfill is not evidence of on-time availability.
        cutoff = eve_cutoff(day, timezone_name)
        recorded = T is not None and forecast_daily_max(
            registry, model=model, run_time=run_iso, day=day, tz_name=timezone_name,
            point=point, available_by=cutoff,
        ) is not None
        if unit == "C":
            if T is not None:
                T = _f_to_c(T)
            if T2 is not None:
                T2 = _f_to_c(T2)
        rows.append(
            {
                **ev,
                "is_test": day >= start,
                "recorded_by_cutoff": recorded,
                "outcomes": outcomes,
                "labels": [o["label"] for o in outcomes],
                "outcome_ids": [o["outcome_id"] for o in outcomes],
                "winner_idx": winner_idx,
                "Y": actuals.get(day),
                "T": T,
                "T2": T2,
                "run_time": run_iso,
            }
        )

    results: list[dict] = []
    for i, row in enumerate(rows):
        if not row["is_test"]:
            continue
        Y = row["Y"]
        if Y is None:
            continue
        day = row["day"]
        # В полдень D-1 его итог ещё неизвестен.
        cutoff_day = day - timedelta(days=1)
        lower = cutoff_day - timedelta(days=error_days) if error_days else date.min
        prev = [r for r in rows[:i] if lower <= r["day"] < cutoff_day]
        train = [r for r in prev if r["T"] is not None and r["Y"] is not None]
        out = {
            "day": day.isoformat(),
            "event_id": row["event_id"],
            "slug": row["slug"],
            "labels": row["labels"],
            "outcome_ids": row["outcome_ids"],
            "winner_idx": row["winner_idx"],
            "Y": Y,
            "T": row["T"],
            "run_time": row["run_time"],
            "recorded_by_cutoff": row["recorded_by_cutoff"],
            "decision_at": iso_utc(eve_cutoff(day, timezone_name)),
        }

        csample = climatology_sample({d: v for d, v in actuals.items() if d < cutoff_day}, day, clim_half_window)
        if len(csample) >= 20:
            cprobs = outcome_probabilities_from_values(csample, row["outcomes"])
            out["clim"] = {
                "n_sample": len(csample),
                "point": statistics.median(csample),
                "probs": cprobs,
                "brier": brier_multiclass(cprobs, row["winner_idx"]),
                "logloss": log_loss(cprobs, row["winner_idx"], clip),
                "crps": crps_empirical(csample, Y),
            }

        if row["T"] is not None and len(train) >= min_train:
            errors = [r["Y"] - r["T"] for r in train]
            out["nwp"] = _nwp_block(
                row["T"], errors, row["outcomes"], Y, row["winner_idx"], clip
            )

        if second_model:
            train2 = [r for r in prev if r.get("T2") is not None and r["Y"] is not None]
            if row.get("T2") is not None and len(train2) >= min_train:
                errors2 = [r["Y"] - r["T2"] for r in train2]
                out["nwp2"] = _nwp_block(
                    row["T2"], errors2, row["outcomes"], Y, row["winner_idx"], clip
                )
            train_ens = [
                r for r in prev
                if r["T"] is not None and r.get("T2") is not None and r["Y"] is not None
            ]
            if (
                row["T"] is not None and row.get("T2") is not None
                and len(train_ens) >= min_train
            ):
                errors_e = [r["Y"] - (r["T"] + r["T2"]) / 2 for r in train_ens]
                out["ens"] = _nwp_block(
                    (row["T"] + row["T2"]) / 2, errors_e, row["outcomes"], Y,
                    row["winner_idx"], clip,
                )
        results.append(out)

    agg = _aggregate(results, clip)
    market = market_comparison(registry, results, clip, timezone_name=timezone_name)
    blocks = _block_comparison(results, n_blocks=3, key="nwp")
    blocks_ens = _block_comparison(results, n_blocks=3, key="ens") if any(
        "ens" in r for r in results
    ) else None
    intraday = evaluate_intraday_quick(
        registry, station_id=station_id, timezone_name=timezone_name, start=start, end=end
    )
    intraday_market = evaluate_intraday_vs_market(
        registry, station_id=station_id, timezone_name=timezone_name, start=start, end=end
    )
    return {
        "params": {
            "station_id": station_id,
            "timezone": timezone_name,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "train_start": effective_train_start.isoformat(),
            "model": model,
            "second_model": second_model,
            "run_hour_utc": run_hour,
            **({"error_days": error_days} if error_days else {}),
            "decision_moment": "T-1 12:00 local (предыдущий номинальный выпуск UTC, только полные сутки)",
            "clim_half_window_days": clim_half_window,
            "min_train": min_train,
            "clip": clip,
            "unit": unit,
            "rounding_assumption": f"непрерывные сценарии округляются до целого °{unit} half-up",
        },
        "dataset": {
            "events_in_window": sum(1 for r in rows if r["is_test"]),
            "train_events": sum(1 for r in rows if not r["is_test"]),
            "rows_used": len(results),
            "events_with_actual": sum(1 for r in rows if r["is_test"] and r["Y"] is not None),
            "recorded_by_cutoff": sum(r["is_test"] and r["recorded_by_cutoff"] for r in rows),
            "events_with_forecast": sum(1 for r in rows if r["is_test"] and r["T"] is not None),
            "skipped": skipped,
            "climatology_years": {
                "min": min(actuals).isoformat() if actuals else None,
                "max": max(actuals).isoformat() if actuals else None,
                "days": len(actuals),
            },
        },
        "metrics": agg,
        "blocks": blocks,
        "blocks_ens": blocks_ens,
        "market": market,
        "intraday_H2": intraday,
        "intraday_H2_vs_market": intraday_market,
        "results": results,
    }


def _aggregate(results: list[dict], clip: float) -> dict:
    agg: dict = {}
    point_models = {
        "climatology_median": lambda r: (r.get("clim") or {}).get("point"),
    }
    for key, prefix in (("nwp", "nwp"), ("nwp2", "nwp2"), ("ens", "ens")):
        point_models[f"{prefix}_raw"] = (lambda k: lambda r: (r.get(k) or {}).get("point_raw"))(key)
        point_models[f"{prefix}_bias_adjusted"] = (
            lambda k: lambda r: (r.get(k) or {}).get("point_adj")
        )(key)
    for name, getter in point_models.items():
        errs = [getter(r) - r["Y"] for r in results if getter(r) is not None]
        if not errs and name not in ("climatology_median", "nwp_raw", "nwp_bias_adjusted"):
            continue
        agg[name] = {
            "n": len(errs),
            "mae": _mean([abs(e) for e in errs]),
            "rmse": math.sqrt(_mean([e * e for e in errs])) if errs else None,
            "bias": _mean(errs),
        }
    for key in ("clim", "nwp", "nwp2", "ens"):
        items = [(r, r[key]) for r in results if key in r]
        if not items and key not in ("clim", "nwp"):
            continue
        probs_pairs = _calibration_pairs(results, key, lambda r: r["winner_idx"])
        agg[key] = {
            "n": len(items),
            "crps": _mean([it["crps"] for _, it in items]),
            "brier": _mean([it["brier"] for _, it in items]),
            "logloss": _mean([it["logloss"] for _, it in items]),
            "zero_prob_winners": sum(1 for r, it in items if it["probs"][r["winner_idx"]] == 0),
            "calibration": calibration_bins(probs_pairs),
        }
    return agg


def _block_comparison(results: list[dict], n_blocks: int = 3, key: str = "nwp") -> dict:
    rows = [r for r in results if "clim" in r and key in r]
    if len(rows) < n_blocks:
        return {"n_common": len(rows), "blocks": []}
    size = len(rows) // n_blocks
    blocks = []
    for b in range(n_blocks):
        chunk = rows[b * size : (b + 1) * size] if b < n_blocks - 1 else rows[b * size :]
        blocks.append(
            {
                "from": chunk[0]["day"],
                "to": chunk[-1]["day"],
                "n": len(chunk),
                "clim_brier": _mean([r["clim"]["brier"] for r in chunk]),
                "nwp_brier": _mean([r[key]["brier"] for r in chunk]),
                "clim_crps": _mean([r["clim"]["crps"] for r in chunk]),
                "nwp_crps": _mean([r[key]["crps"] for r in chunk]),
            }
        )
    return {
        "n_common": len(rows),
        "challenger": key,
        "blocks": blocks,
        "nwp_brier_better_blocks": sum(1 for b in blocks if b["nwp_brier"] < b["clim_brier"]),
        "nwp_crps_better_blocks": sum(1 for b in blocks if b["nwp_crps"] < b["clim_crps"]),
    }


def market_comparison(
    registry: Registry,
    results: list[dict],
    clip: float = CLIP,
    *,
    timezone_name: str,
    decision_hour_local: int = 12,
    decision_offset_days: int = -1,
) -> dict:
    """Сравнение моделей с рынком на общих датах (нормированные середины цен на момент решения).

    Если задан ``timezone_name``, цены берутся строго на момент решения T+offset в
    decision_hour_local пояса станции (а не «последняя доступная» точка: после докачки
    внутридневных моментов последняя точка — уже после закрытия торгов).
    """
    tz = ZoneInfo(timezone_name)
    common: list[dict] = []
    for r in results:
        prices: dict[str, float] = {}
        day = date.fromisoformat(r["day"]) if isinstance(r["day"], str) else r["day"]
        decision_local = datetime.combine(
            day + timedelta(days=decision_offset_days),
            datetime.min.time().replace(hour=decision_hour_local),
            tzinfo=tz,
        )
        as_of_iso = iso_utc(decision_local.astimezone(timezone.utc))
        rows = registry.conn.execute(
            "SELECT outcome_id, price FROM market_price_points WHERE event_id=? AND as_of=? AND unixepoch(as_of)-ts BETWEEN 0 AND 900",
            (r["event_id"], as_of_iso),
        ).fetchall()
        for row in rows:
            if row["outcome_id"] not in prices and row["price"] is not None:
                prices[row["outcome_id"]] = float(row["price"])
        if not prices or any(oid not in prices for oid in r["outcome_ids"]):
            continue
        raw = [prices[oid] for oid in r["outcome_ids"]]
        total = sum(raw)
        if total <= 0:
            continue
        probs = [p / total for p in raw]
        common.append(
            {
                "brier": brier_multiclass(probs, r["winner_idx"]),
                "logloss": log_loss(probs, r["winner_idx"], clip),
                "zero_prob_winners": 1 if probs[r["winner_idx"]] == 0 else 0,
                "probs": probs,
                "winner_idx": r["winner_idx"],
                "day": r["day"],
                "event_id": r["event_id"],
                "labels": r["labels"],
            }
        )
    result: dict = {"n_events": len(common)}
    if not common:
        return result
    pairs = []
    for c in common:
        for k, p in enumerate(c["probs"]):
            pairs.append((p, 1.0 if k == c["winner_idx"] else 0.0))
    result["market"] = {
        "brier": _mean([c["brier"] for c in common]),
        "logloss": _mean([c["logloss"] for c in common]),
        "zero_prob_winners": sum(c["zero_prob_winners"] for c in common),
        "calibration": calibration_bins(pairs),
    }
    by_event = {r["event_id"]: r for r in results}
    for key in ("clim", "nwp", "nwp2", "ens"):
        items = [
            (by_event[c["event_id"]], by_event[c["event_id"]][key])
            for c in common
            if key in by_event[c["event_id"]]
        ]
        if not items:
            continue
        paired = [c for c in common if key in by_event[c["event_id"]]]
        result[f"{key}_on_market_subset"] = {
            "market_logloss": _mean([c["logloss"] for c in paired]),
            "paired_brier": {
                name: _mean([by_event[c["event_id"]][name]["brier"] for c in paired])
                for name in ("clim", "nwp", "ens")
                if all(name in by_event[c["event_id"]] for c in paired)
            },
            "market_brier": _mean([c["brier"] for c in paired]),
            "n": len(items),
            "brier": _mean([it["brier"] for _, it in items]),
            "logloss": _mean([it["logloss"] for _, it in items]),
            "crps": _mean([it["crps"] for _, it in items]),
        }
    result["dates"] = [common[0]["day"], common[-1]["day"]]
    return result


def evaluate_intraday_vs_market(
    registry: Registry,
    *,
    station_id: str,
    timezone_name: str,
    start: date,
    end: date,
    decision_hour_local: int = 12,
    min_train: int = 14,
    clip: float = CLIP,
) -> dict:
    """H2: вероятности диапазонов из M + прошлые остатки R и сравнение с рыночными ценами
    на тот же внутридневной момент (as_of T decision_hour_local)."""
    tz = ZoneInfo(timezone_name)
    actuals = load_daily_actuals(registry, station_id)
    unit = station_outcome_unit(registry, station_id)
    if unit == "C":
        actuals = {d: _f_to_c(v) for d, v in actuals.items()}
    events = event_defs(
        registry, station_id=station_id, start=start, end=end, timezone_name=timezone_name
    )
    by_day = {e["day"]: e for e in events}

    rows = registry.conn.execute(
        """
        SELECT observed_at, value FROM observations
        WHERE station_id=? AND variable='temperature_2m' ORDER BY observed_at
        """,
        (station_id,),
    ).fetchall()
    per_day: dict[date, list[tuple[float, float]]] = {}
    for r in rows:
        dt = parse_utc(r["observed_at"])
        if dt is None:
            continue
        dl = dt.astimezone(tz)
        valuation = float(r["value"])
        if unit == "C":
            valuation = _f_to_c(valuation)
        per_day.setdefault(dl.date(), []).append((dl.hour + dl.minute / 60.0, valuation))

    hist_r: list[float] = []
    items: list[dict] = []
    for day in sorted(per_day):
        obs = per_day[day]
        Y = actuals.get(day, max(v for _, v in obs))
        before = [v for h, v in obs if h <= decision_hour_local]
        if not before:
            continue
        M = max(before)
        R = Y - M
        ev = by_day.get(day)
        if ev is not None and len(hist_r) >= min_train:
            outcomes = load_outcomes(registry, ev["event_id"])
            winner_idx = next(
                (i for i, o in enumerate(outcomes) if o["outcome_id"] == ev["winner"]), None
            )
            if outcomes and winner_idx is not None:
                scenarios = [M + r for r in hist_r]
                probs = outcome_probabilities_from_values(scenarios, outcomes)
                items.append(
                    {
                        "day": day.isoformat(),
                        "event_id": ev["event_id"],
                        "labels": [o["label"] for o in outcomes],
                        "outcome_ids": [o["outcome_id"] for o in outcomes],
                        "winner_idx": winner_idx,
                        "M": M,
                        "Y": Y,
                        "R": R,
                        "probs": probs,
                        "brier": brier_multiclass(probs, winner_idx),
                        "logloss": log_loss(probs, winner_idx, clip),
                    }
                )
        hist_r.append(R)

    for item in items:
        day = date.fromisoformat(item["day"])
        decision_local = datetime.combine(
            day, datetime.min.time().replace(hour=decision_hour_local), tzinfo=tz
        )
        as_of_iso = iso_utc(decision_local.astimezone(timezone.utc))
        rows_p = registry.conn.execute(
            "SELECT outcome_id, price FROM market_price_points WHERE event_id=? AND as_of=? AND unixepoch(as_of)-ts BETWEEN 0 AND 900",
            (item["event_id"], as_of_iso),
        ).fetchall()
        prices = {r["outcome_id"]: float(r["price"]) for r in rows_p if r["price"] is not None}
        if all(oid in prices for oid in item["outcome_ids"]):
            raw = [prices[oid] for oid in item["outcome_ids"]]
            total = sum(raw)
            if total > 0:
                mp = [p / total for p in raw]
                item["market"] = {
                    "probs": mp,
                    "brier": brier_multiclass(mp, item["winner_idx"]),
                    "logloss": log_loss(mp, item["winner_idx"], clip),
                }

    common = [i for i in items if "market" in i]
    return {
        "decision_hour_local": decision_hour_local,
        "n": len(items),
        "model": {
            "brier": _mean([i["brier"] for i in items]),
            "logloss": _mean([i["logloss"] for i in items]),
        },
        "common_with_market": {
            "n": len(common),
            "dates": [common[0]["day"], common[-1]["day"]] if common else None,
            "model_brier": _mean([i["brier"] for i in common]),
            "model_logloss": _mean([i["logloss"] for i in common]),
            "market_brier": _mean([i["market"]["brier"] for i in common]),
            "market_logloss": _mean([i["market"]["logloss"] for i in common]),
        },
        "items": items,
    }


def evaluate_intraday_quick(
    registry: Registry,
    *,
    station_id: str,
    timezone_name: str,
    start: date,
    end: date,
    decision_hour_local: int = 12,
    min_train: int = 14,
) -> dict:
    """Предварительная проверка H2: T_final = M + R по наблюдениям до decision_hour_local."""
    tz = ZoneInfo(timezone_name)
    actuals = load_daily_actuals(registry, station_id)
    unit = station_outcome_unit(registry, station_id)
    if unit == "C":
        actuals = {d: _f_to_c(v) for d, v in actuals.items()}
    rows = registry.conn.execute(
        """
        SELECT observed_at, value FROM observations
        WHERE station_id=? AND variable='temperature_2m' ORDER BY observed_at
        """,
        (station_id,),
    ).fetchall()
    per_day: dict[date, list[tuple[float, float]]] = {}
    for r in rows:
        dt = parse_utc(r["observed_at"])
        if dt is None:
            continue
        dt_local = dt.astimezone(tz)
        value_local = float(r["value"])
        if unit == "C":
            value_local = _f_to_c(value_local)
        per_day.setdefault(dt_local.date(), []).append(
            (dt_local.hour + dt_local.minute / 60.0, value_local)
        )

    hist_r: list[float] = []
    items: list[dict] = []
    for day in sorted(per_day):
        obs = per_day[day]
        Y = actuals.get(day, max(v for _, v in obs))
        before = [v for h, v in obs if h <= decision_hour_local]
        if not before:
            continue
        M = max(before)
        R = Y - M
        if start <= day <= end and len(hist_r) >= min_train:
            med_r = statistics.median(hist_r)
            items.append(
                {
                    "day": day.isoformat(),
                    "M": M,
                    "Y": Y,
                    "R": R,
                    "point_median_R": M + med_r,
                    "ae_persistence": abs(M - Y),
                    "ae_median_R": abs(M + med_r - Y),
                }
            )
        hist_r.append(R)

    return {
        "decision_hour_local": decision_hour_local,
        "n": len(items),
        "mean_R": _mean([i["R"] for i in items]),
        "mae_persistence": _mean([i["ae_persistence"] for i in items]),
        "mae_median_R": _mean([i["ae_median_R"] for i in items]),
        "examples": items[:3],
    }


# --------------------------------------------------------------------------
# отчёт
# --------------------------------------------------------------------------
def _fmt(x, digits: int = 3) -> str:
    if x is None:
        return "—"
    return f"{x:.{digits}f}".replace(".", ",")


def render_mvp_report(result: dict) -> str:
    p = result["params"]
    unit = p.get("unit", "F")
    d = result["dataset"]
    m = result["metrics"]
    lines: list[str] = []
    add = lines.append
    add("# mvp_report — погодный MVP и предварительная проверка гипотез (этап 2)")
    add("")
    add(f"- Станция: {p['station_id']} ({p['timezone']}); период теста: {p['start']} … {p['end']}")
    add(f"- Обучение ошибок NWP: прошлые даты с {p['train_start']} (строго раньше оцениваемой).")
    add(f"- Модель NWP: {p['model']}, момент решения: {p['decision_moment']}")
    add(f"- Климатология: окно ±{p['clim_half_window_days']} дн., прошлые данные {d['climatology_years']['min']} … {d['climatology_years']['max']} ({d['climatology_years']['days']} сут)")
    add(f"- Walk-forward: обучение по завершённым суткам до D-2 включительно (минимум {p['min_train']} пар).")
    add(f"- Допущения: {p['rounding_assumption']}; log loss с отсечкой p ≥ {p['clip']:g}; "
        f"актуал — суточный максимум °{unit} по IEM ASOS (часовые METAR + SPECIAL).")
    add("")
    add("## 1. Данные")
    add("")
    add(f"- Событий в тестовом окне (RESOLVED): {d['events_in_window']} "
        f"(из них в обучении ошибок: {d.get('train_events', 0)} вне окна); "
        f"использовано строк: {d['rows_used']}; с актуалом: {d['events_with_actual']}; "
        f"с прогнозом: {d['events_with_forecast']}; пропуски: {d['skipped']}")
    add("")
    add(f"- Полный выпуск {p['model']} фактически записан к моменту решения для {d['recorded_by_cutoff']} из {d['events_in_window']} событий. Метрики ниже относятся к архивной реконструкции.")
    add("")
    add("## 2. Точечные прогнозы")
    add("")
    add(f"| Модель | n | MAE, °{unit} | RMSE, °{unit} | Bias, °{unit} |")
    add("|---|---:|---:|---:|---:|")
    point_rows = [
        ("climatology_median", "Климатология (медиана окна)"),
        ("nwp_raw", f"{p['model']} сырой (run {p['run_hour_utc']}Z)"),
        ("nwp_bias_adjusted", f"{p['model']} + постоянная поправка bias"),
    ]
    if p.get("second_model") and "nwp2_raw" in m:
        point_rows += [
            ("nwp2_raw", f"{p['second_model']} сырой"),
            ("nwp2_bias_adjusted", f"{p['second_model']} + постоянная поправка bias"),
        ]
    if "ens_raw" in m:
        point_rows += [
            ("ens_raw", "Ансамбль (среднее моделей) сырой"),
            ("ens_bias_adjusted", "Ансамбль + постоянная поправка bias"),
        ]
    for name, label in point_rows:
        row = m[name]
        add(f"| {label} | {row['n']} | {_fmt(row['mae'], 2)} | {_fmt(row['rmse'], 2)} | {_fmt(row['bias'], 2)} |")
    add("")
    add("## 3. Вероятности диапазонов")
    add("")
    add("| Модель | n | CRPS | Brier (multiclass) | Log loss | Победителей с p=0 |")
    add("|---|---:|---:|---:|---:|---:|")
    add(f"| Климатология | {m['clim']['n']} | {_fmt(m['clim']['crps'])} | {_fmt(m['clim']['brier'])} | "
        f"{_fmt(m['clim']['logloss'])} | {m['clim']['zero_prob_winners']} |")
    add(f"| {p['model']} + эмпир. ошибки | {m['nwp']['n']} | {_fmt(m['nwp']['crps'])} | {_fmt(m['nwp']['brier'])} | "
        f"{_fmt(m['nwp']['logloss'])} | {m['nwp']['zero_prob_winners']} |")
    if m.get("nwp2", {}).get("n"):
        add(f"| {p.get('second_model')} + эмпир. ошибки | {m['nwp2']['n']} | {_fmt(m['nwp2']['crps'])} | "
            f"{_fmt(m['nwp2']['brier'])} | {_fmt(m['nwp2']['logloss'])} | {m['nwp2']['zero_prob_winners']} |")
    if m.get("ens", {}).get("n"):
        add(f"| Ансамбль (среднее моделей) + эмпир. ошибки | {m['ens']['n']} | {_fmt(m['ens']['crps'])} | "
            f"{_fmt(m['ens']['brier'])} | {_fmt(m['ens']['logloss'])} | {m['ens']['zero_prob_winners']} |")
    add("")
    add("Калибровка (доля наблюдений с исходом по группам вероятности):")
    add("")
    add("| Группа p | Климатология: n / средняя p / частота | NWP: n / средняя p / частота |")
    add("|---|---|---|")
    clim_bins = m["clim"]["calibration"]
    nwp_bins = m["nwp"]["calibration"]
    for cb, nb in zip(clim_bins, nwp_bins):
        add(f"| {cb['bin']} | {cb['n']} / {_fmt(cb['mean_p'], 2)} / {_fmt(cb['freq'], 2)} | "
            f"{nb['n']} / {_fmt(nb['mean_p'], 2)} / {_fmt(nb['freq'], 2)} |")
    add("")
    add("## 4. Сравнение с рынком на общих датах")
    add("")
    mk = result["market"]
    if mk.get("n_events", 0) == 0:
        add("Котировки на момент решения для общих дат отсутствуют (запустите `predix ingest prices`).")
    else:
        add(f"- Общих событий (все диапазоны имеют цену на момент T-1 12:00 локально): {mk['n_events']} "
            f"({mk.get('dates', ['—', '—'])[0]} … {mk.get('dates', ['—', '—'])[1]})")
        add(f"- Цены: history as_of на T-1 12:00 локально, нормированы на сумму 1 (рыночный ориентир).")
        add("")
        add("| Прогноз | n | Brier | Log loss |")
        add("|---|---:|---:|---:|")
        add(f"| Рынок (нормированные цены) | {mk['n_events']} | {_fmt(mk['market']['brier'])} | {_fmt(mk['market']['logloss'])} |")
        market_rows = [("clim_on_market_subset", "Климатология"),
                       ("nwp_on_market_subset", f"{p['model']} + эмпир. ошибки")]
        if mk.get("nwp2_on_market_subset"):
            market_rows.append(("nwp2_on_market_subset", f"{p.get('second_model')} + эмпир. ошибки"))
        if mk.get("ens_on_market_subset"):
            market_rows.append(("ens_on_market_subset", "Ансамбль + эмпир. ошибки"))
        for key, label in market_rows:
            sub = mk.get(key) or {}
            if sub.get("n"):
                label += f" (рынок на этих датах {_fmt(sub['market_brier'])})"
            add(f"| {label} | {sub.get('n', 0)} | {_fmt(sub.get('brier'))} | {_fmt(sub.get('logloss'))} |")
        add("")
        add("Осторожно: это короткое пересечение дат; рыночная цена — history-точка (не mid стакана) "
            "и нормирована; для исполнения такие вероятности не используются.")
    add("")

    ref = next((r for r in reversed(result["results"]) if "nwp" in r and "clim" in r), None)
    if ref:
        add("## 5. Эталонное событие (последнее в окне)")
        add("")
        t_ref = f"{ref['T']:.1f}" if ref['T'] is not None else "—"
        add(f"Событие `{ref['slug']}` за {ref['day']}: факт суточный максимум **{ref['Y']:.1f}°{unit}**, "
            f"выпуск {t_ref}°{unit} (сырой максимум по шагам).")
        add("")
        add("| Диапазон | Климатология | NWP + эмпир. ошибки | Факт |")
        add("|---|---:|---:|---:|")
        for i, label in enumerate(ref["labels"]):
            add(f"| {label} | {_fmt(ref['clim']['probs'][i], 3)} | {_fmt(ref['nwp']['probs'][i], 3)} | "
                f"{'1' if i == ref['winner_idx'] else '0'} |")
        add("")

    add("## 6. Проверка гипотез")
    add("")
    add("### H1. Ошибки NWP зависят от станции и погоды")
    add("")
    crps_better = (m["nwp"]["crps"] is not None and m["clim"]["crps"] is not None
                   and m["nwp"]["crps"] < m["clim"]["crps"])
    brier_better = (m["nwp"]["brier"] is not None and m["clim"]["brier"] is not None
                    and m["nwp"]["brier"] < m["clim"]["brier"])
    add(f"- CRPS: климатология {_fmt(m['clim']['crps'])} → NWP+ошибки {_fmt(m['nwp']['crps'])}; "
        f"Brier: {_fmt(m['clim']['brier'])} → {_fmt(m['nwp']['brier'])}; "
        f"log loss: {_fmt(m['clim']['logloss'])} → {_fmt(m['nwp']['logloss'])}.")
    add(f"- Точечные: MAE климатологии {_fmt(m['climatology_median']['mae'], 2)} °{unit}, "
        f"NWP сырой {_fmt(m['nwp_raw']['mae'], 2)} °{unit}, с поправкой bias {_fmt(m['nwp_bias_adjusted']['mae'], 2)} °{unit}.")
    bl = result["blocks"]
    if bl.get("blocks"):
        add(f"- По {len(bl['blocks'])} временным блокам NWP лучше климатологии по Brier в "
            f"{bl['nwp_brier_better_blocks']} из {len(bl['blocks'])}, по CRPS — в {bl['nwp_crps_better_blocks']} из {len(bl['blocks'])}.")
        for b in bl["blocks"]:
            add(f"  - {b['from']} … {b['to']} (n={b['n']}): Brier {_fmt(b['clim_brier'])} → {_fmt(b['nwp_brier'])}, "
                f"CRPS {_fmt(b['clim_crps'])} → {_fmt(b['nwp_crps'])}")
    if m.get("ens", {}).get("n"):
        add(f"- Ансамбль (среднее {p['model']} и {p.get('second_model')}): Brier {_fmt(m['ens']['brier'])}, "
            f"CRPS {_fmt(m['ens']['crps'])}, log loss {_fmt(m['ens']['logloss'])}; "
            f"относительно {p['model']} Brier {_fmt(m['nwp']['brier'])}.")
        be = result.get("blocks_ens")
        if be and be.get("blocks"):
            add(f"  Ансамбль лучше климатологии по Brier в {be['nwp_brier_better_blocks']} из {len(be['blocks'])} блоков; "
                f"Brier ансамбля по блокам: " + ", ".join(_fmt(b["nwp_brier"]) for b in be["blocks"]) + ".")
    if mk.get("n_events"):
        sub_n = mk.get("nwp_on_market_subset") or {}
        sub_c = mk.get("clim_on_market_subset") or {}
        sub_e = mk.get("ens_on_market_subset") or {}
        for label, sub in (("NWP", sub_n), ("Ансамбль", sub_e), ("Климатология", sub_c)):
            if sub:
                add(f"- {label} на общих датах (n={sub['n']}), Brier {_fmt(sub['brier'])}, рынок {_fmt(sub['market_brier'])}.")
    if not m["nwp"]["n"]:
        add("- H1 не оценена. Недостаточно полных прогнозов до момента решения и обучающих пар.")
    elif crps_better and brier_better:
        add("- H1 предварительно. Средние CRPS и Brier NWP ниже климатологии. Объёмы выборок см. выше.")
    add("")
    add("### H2. Внутри дня можно оценить остаток прогрева (предварительно)")
    add("")
    h2 = result["intraday_H2"]
    h2m = result.get("intraday_H2_vs_market") or {}
    if h2.get("n"):
        add(f"- Решение в {h2['decision_hour_local']}:00 локально; дней: {h2['n']}; "
            f"MAE персистентности (M) {_fmt(h2['mae_persistence'], 2)} °{unit}; "
            f"MAE «M + медиана прошлых R» {_fmt(h2['mae_median_R'], 2)} °{unit}; средний остаток R {_fmt(h2['mean_R'], 2)} °{unit}.")
    if h2m.get("n"):
        mod = h2m["model"]
        add(f"- Вероятности диапазонов из сценариев M + прошлые R (n={h2m['n']}): "
            f"Brier {_fmt(mod['brier'])}, log loss {_fmt(mod['logloss'])}.")
        cm = h2m.get("common_with_market") or {}
        if cm.get("n"):
            add(f"- Сравнение с рынком внутри дня на общих датах ({cm['n']} шт., "
                f"{cm['dates'][0]} … {cm['dates'][1]}): модель Brier {_fmt(cm['model_brier'])}, "
                f"log loss {_fmt(cm['model_logloss'])}; рынок Brier {_fmt(cm['market_brier'])}, "
                f"log loss {_fmt(cm['market_logloss'])} (цены as_of на {h2m['decision_hour_local']}:00 локально, нормированы).")
            verdict = ("модель H2 лучше рынка по Brier" if cm["model_brier"] < cm["market_brier"]
                       else "рынок по Brier лучше модели H2")
            add(f"- Предварительный вердикт H2: {verdict}; выборка короткая, издержки не учтены.")
        else:
            add("- Внутридневные рыночные цены на момент решения отсутствуют "
                "(нужен `predix ingest prices --offset-days 0`).")
    elif not h2.get("n"):
        add("- Недостаточно внутридневных наблюдений; запустите `predix ingest observations` за период.")
    add("")
    add("### H3. Рынок реагирует на новую информацию с задержкой")
    add("")
    add("- Парные окна от момента получения METAR см. в отдельном отчёте [H3](h3.md).")
    add("")
    add("## 7. Ограничения")
    add("")
    add("- Архивная оценка. Время публикации прогнозов и наблюдений не подтверждено. Для H2 используется время наблюдения. Возраст цен до 15 минут.")
    add("- Выборка короткая (один сезон, один город), метрики — предварительные; итоговый тест не проводился.")
    add("- Актуал — IEM ASOS (часовые METAR + SPECIAL), может изредка расходиться с официальным исходом на пике (см. settlement_audit).")
    add("- Рыночные цены — точки history `as_of` на T-1 12:00 локально, нормированные; для исполнения не используются.")
    add("- Комиссии, спред и симулятор исполнения (этап 3) в этот отчёт не входят.")
    return "\n".join(lines) + "\n"


def run_mvp_evaluation(
    registry: Registry,
    *,
    station_id: str,
    timezone_name: str,
    start: date,
    end: date,
    out_dir: Path,
    data_dir: Path,
    train_start: date | None = None,
    model: str = "ecmwf_ifs",
    second_model: str | None = None,
    run_hour: int = 12,
    clim_half_window: int = 15,
    min_train: int = 10,
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    result = evaluate_mvp(
        registry,
        station_id=station_id,
        timezone_name=timezone_name,
        start=start,
        end=end,
        train_start=train_start,
        model=model,
        second_model=second_model,
        run_hour=run_hour,
        clim_half_window=clim_half_window,
        min_train=min_train,
    )
    (data_dir / "mvp_eval.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    (out_dir / "mvp_report.md").write_text(render_mvp_report(result), encoding="utf-8")
    return result
