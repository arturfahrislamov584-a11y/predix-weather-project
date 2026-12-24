"""Сравнение накопленной истории и окна 45 завершённых суток по Brier.

Переиспользует evaluate_mvp (walk-forward) из src/predix/models/mvp.py.
Открывает БД только для чтения. Не хранит состояние: на каждый вызов
пересчитывает оба окна на одних и тех же событиях проверки.
"""
from __future__ import annotations

import statistics
import sqlite3
from datetime import date, timedelta

from predix.models.mvp import evaluate_mvp


class ReadOnlyRegistry:
    """Минимальный обёртка над самой БД без миграций и записи."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn


def analyze_station(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    tz_name: str,
    start: date,
    end: date,
    history: date | None = None,
    run_hour: int = 12,
    second_model: str = "gfs_global",
) -> dict:
    history = history or (start - timedelta(days=73))
    shim = ReadOnlyRegistry(conn)
    full = evaluate_mvp(
        shim, station_id=station_id, timezone_name=tz_name,
        start=start, end=end, train_start=history,
        second_model=second_model, run_hour=run_hour,
    )
    recent = evaluate_mvp(
        shim, station_id=station_id, timezone_name=tz_name,
        start=start, end=end, train_start=history,
        second_model=second_model, run_hour=run_hour, error_days=45,
    )
    full_by_event = {r["event_id"]: r for r in full["results"]}
    recent_by_event = {r["event_id"]: r for r in recent["results"]}
    shared_events = [e for e in full_by_event if e in recent_by_event]

    rows = []
    for ev in shared_events:
        f, r = full_by_event[ev], recent_by_event[ev]
        if "ens" in f and "ens" in r:
            rows.append({
                "event_id": ev,
                "day": f["day"],
                "brier_full": f["ens"]["brier"],
                "brier_recent": r["ens"]["brier"],
                "n_train_full": f["ens"]["n_train"],
                "n_train_recent": r["ens"]["n_train"],
            })

    full_with_ens = sum(1 for r in full["results"] if "ens" in r)
    recent_with_ens = sum(1 for r in recent["results"] if "ens" in r)
    missing = {
        "events_full": len(full["results"]),
        "events_recent": len(recent["results"]),
        "with_ens_full": full_with_ens,
        "with_ens_recent": recent_with_ens,
        "no_ens_full": len(full["results"]) - full_with_ens,
        "no_ens_recent": len(recent["results"]) - recent_with_ens,
    }

    mean_full = statistics.fmean([x["brier_full"] for x in rows]) if rows else None
    mean_recent = statistics.fmean([x["brier_recent"] for x in rows]) if rows else None
    delta = (mean_full - mean_recent) if (rows and mean_full is not None and mean_recent is not None) else None

    return {
        "station_id": station_id,
        "timezone": tz_name,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "history": history.isoformat(),
        "n_shared": len(rows),
        "mean_brier_full": mean_full,
        "mean_brier_recent": mean_recent,
        "delta_full_minus_recent": delta,
        "median_brier_full": statistics.median([x["brier_full"] for x in rows]) if rows else None,
        "median_brier_recent": statistics.median([x["brier_recent"] for x in rows]) if rows else None,
        "missing": missing,
        "pair_rows": rows,
    }


def analyze_all(
    conn: sqlite3.Connection,
    *,
    stations: list[str] | None,
    start: date,
    end: date,
    history: date | None = None,
    run_hour: int = 12,
) -> dict:
    from predix.research.weather.independence import load_stations

    if stations:
        wanted = set(stations)
        station_rows = [(s, z) for s, z in load_stations(conn) if s in wanted]
    else:
        station_rows = load_stations(conn)
    station_rows = [(s, z) for s, z in station_rows if z]

    results = []
    for sid, tz in station_rows:
        results.append(analyze_station(
            conn, station_id=sid, tz_name=tz,
            start=start, end=end, history=history, run_hour=run_hour,
        ))
    pairs = []
    for s in results:
        for r in s["pair_rows"]:
            pairs.append(r)
    pooled_full = statistics.fmean([p["brier_full"] for p in pairs]) if pairs else None
    pooled_recent = statistics.fmean([p["brier_recent"] for p in pairs]) if pairs else None
    return {
        "stations": results,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "history": (history or (start - timedelta(days=73))).isoformat(),
        "run_hour": run_hour,
        "n_pairs": len(pairs),
        "pooled_brier_full": pooled_full,
        "pooled_brier_recent": pooled_recent,
        "pooled_delta": (pooled_full - pooled_recent) if (pooled_full is not None and pooled_recent is not None) else None,
    }
