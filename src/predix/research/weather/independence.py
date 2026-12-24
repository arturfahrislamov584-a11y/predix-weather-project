"""Проверка независимости прогнозов между моделями на каждой станции.

Алгоритм не зависит от списка моделей: список моделей, даты и параметры
передаются явно. Сопоставляет только одну точку, одну физическую величину
(temperature_2m), одну единицу, одинаковый выпуск (archive_run с run_hour)
и одинаковые часы прогноза. Учитываются локальные сутки в 23, 24 и 25 часов.
"""
from __future__ import annotations

import math
import sqlite3
import statistics
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from predix.domain.calendar import settlement_day_bounds
from predix.audit.timeutil import iso_utc
from predix.models.mvp import _f_to_c, archive_run, eve_cutoff

VARIABLE = "temperature_2m"


# --------------------------------------------------------------------------
# Утилиты
# --------------------------------------------------------------------------
def to_station_unit(value_f: float, unit: str) -> float:
    """Принимает значение в °F (единица хранения daily_actuals/forecast_values)."""
    return _f_to_c(value_f) if str(unit).upper() == "C" else value_f


def expected_hours(day: date, tz_name: str) -> int:
    """Ожидаемое число часовых шагов в локальных расчётных сутках (23/24/25)."""
    start_utc, end_utc = settlement_day_bounds(day, tz_name)
    return int((end_utc - start_utc).total_seconds() / 3600)


def pearson(xs: list[float], ys: list[float]) -> float | None:
    """Корреляция Пирсона; None при недостаточном числе точек или нулевой дисперсии."""
    n = len(xs)
    if n < 2 or len(ys) != n:
        return None
    mx = statistics.fmean(xs)
    my = statistics.fmean(ys)
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx == 0.0 or sy == 0.0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)


def pearson_reason(xs: list[float], ys: list[float]) -> str:
    if len(xs) < 2:
        return "менее двух общих точек для корреляции"
    if all(x == xs[0] for x in xs):
        return "нулевая дисперсия ошибок первой модели"
    if all(y == ys[0] for y in ys):
        return "нулевая дисперсия ошибок второй модели"
    return "корреляция не определена"


# --------------------------------------------------------------------------
# Загрузка рядов
# --------------------------------------------------------------------------
@dataclass
class ModelSeries:
    model: str
    times: list[str] = field(default_factory=list)
    values: list[float] = field(default_factory=list)
    expected_hours: int = 0
    recorded_by_cutoff: bool = False

    @property
    def complete(self) -> bool:
        return self.expected_hours > 0 and len(self.times) == self.expected_hours

    @property
    def daily_max(self) -> float | None:
        return max(self.values) if self.values else None


def load_series(
    conn: sqlite3.Connection,
    *,
    model: str,
    run_time: str,
    point: str,
    day: date,
    tz_name: str,
    cutoff: datetime,
) -> ModelSeries:
    """Читает часовые значения модели внутри локальных суток day.

    recorded_by_cutoff — серия полностью доступна к cutoff (run_time и
    ingested_at не позже cutoff, все часы на месте): своевременная запись.
    Иначе — архивная реконструкция.
    """
    start_utc, end_utc = settlement_day_bounds(day, tz_name)
    rows = conn.execute(
        "SELECT valid_time, value FROM forecast_values "
        "WHERE model=? AND run_time=? AND variable=? AND point=? "
        "AND valid_time>=? AND valid_time<? ORDER BY valid_time",
        (model, run_time, VARIABLE, point, iso_utc(start_utc), iso_utc(end_utc)),
    ).fetchall()
    times = [r["valid_time"] for r in rows]
    values = [float(r["value"]) for r in rows]
    series = ModelSeries(
        model=model,
        times=times,
        values=values,
        expected_hours=int((end_utc - start_utc).total_seconds() / 3600),
    )
    c_iso = iso_utc(cutoff)
    rec = conn.execute(
        "SELECT COUNT(DISTINCT valid_time) AS n FROM forecast_values "
        "WHERE model=? AND run_time=? AND variable=? AND point=? "
        "AND valid_time>=? AND valid_time<? AND run_time<=? AND ingested_at<=?",
        (model, run_time, VARIABLE, point,
         iso_utc(start_utc), iso_utc(end_utc), c_iso, c_iso),
    ).fetchone()
    series.recorded_by_cutoff = bool(rec and rec["n"] == series.expected_hours)
    return series


def build_pair_days(
    conn: sqlite3.Connection,
    *,
    models: list[str],
    day: date,
    tz_name: str,
    point: str,
    run_hour: int,
) -> dict:
    """Сопоставленные ряды по всем моделям для одного дня."""
    cutoff = eve_cutoff(day, tz_name)
    run_iso = iso_utc(archive_run(day, tz_name, run_hour))
    pair = {
        "day": day.isoformat(),
        "run_time": run_iso,
        "expected_hours": expected_hours(day, tz_name),
        "models": {},
    }
    for m in models:
        pair["models"][m] = load_series(
            conn, model=m, run_time=run_iso, point=point,
            day=day, tz_name=tz_name, cutoff=cutoff,
        )
    return pair


def identical_series(a: ModelSeries, b: ModelSeries) -> bool:
    """Полное совпадение рядов: одинаковые часы и точные значения."""
    if not (a.complete and b.complete):
        return False
    return a.times == b.times and all(x == y for x, y in zip(a.values, b.values))


def day_rows(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d = date.fromordinal(d.toordinal() + 1)


# --------------------------------------------------------------------------
# Анализ по станции
# --------------------------------------------------------------------------
def _station_unit(conn: sqlite3.Connection, station_id: str) -> str:
    u = conn.execute(
        "SELECT o.unit AS unit FROM outcomes o JOIN events e ON e.event_id=o.event_id "
        "WHERE e.station_id=? AND o.unit IS NOT NULL AND o.unit<>'' LIMIT 1",
        (station_id,),
    ).fetchone()
    return str(u["unit"]).upper() if u and u["unit"] else "F"


def analyze_station(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    tz_name: str,
    models: list[str],
    start: date,
    end: date,
    run_hour: int = 12,
) -> dict:
    """Анализ независимости моделей для одной станции.

    Возвращает сводку по парам (дефолтный расчёт для 2 моделей) и список дней.
    """
    row = conn.execute(
        "SELECT latitude, longitude FROM stations WHERE station_id=?", (station_id,)
    ).fetchone()
    if row is None:
        return {"station_id": station_id, "error": "станция не найдена", "days": [],
                "days_total": 0, "pair_summaries": []}
    point = f"{row['latitude']},{row['longitude']}"
    unit = _station_unit(conn, station_id)

    actuals = {
        date.fromisoformat(r["date"]): float(r["tmax_f"])
        for r in conn.execute(
            "SELECT date, tmax_f FROM daily_actuals WHERE station_id=?", (station_id,)
        ).fetchall()
    }

    days = []
    for day in day_rows(start, end):
        pair = build_pair_days(conn, models=models, day=day, tz_name=tz_name,
                               point=point, run_hour=run_hour)
        actual_f = actuals.get(day)
        pair["actual_station"] = (
            to_station_unit(actual_f, unit) if actual_f is not None else None
        )
        for m in models:
            s = pair["models"][m]
            s.max_station = (
                to_station_unit(s.daily_max, unit)
                if s.complete and s.daily_max is not None else None
            )
        pair["pairwise"] = {}
        for i in range(len(models)):
            for j in range(i + 1, len(models)):
                m0, m1 = models[i], models[j]
                s0, s1 = pair["models"][m0], pair["models"][m1]
                key = f"{m0}|{m1}"
                entry = {
                    "m0": m0, "m1": m1,
                    "identical": identical_series(s0, s1),
                    "max_diff": None,
                    "max_only_equal": False,
                    "errors": {},
                }
                if s0.complete and s1.complete:
                    max_diff = abs(s0.max_station - s1.max_station)
                    entry["max_diff"] = max_diff
                    entry["max_only_equal"] = max_diff < 1e-9
                    if pair["actual_station"] is not None:
                        entry["errors"] = {
                            m0: s0.max_station - pair["actual_station"],
                            m1: s1.max_station - pair["actual_station"],
                        }
                pair["pairwise"][key] = entry
        days.append(pair)

    # Дни, общие для всех моделей (для пар с тремя и более моделями пары
    # считаются отдельно — по своим двум моделям, см. matched_pair ниже).
    matched = [d for d in days if all(d["models"][m].complete for m in models)]
    both_recorded = [d for d in days if all(d["models"][m].recorded_by_cutoff for m in models)]

    pair_summaries = []
    for i in range(len(models)):
        for j in range(i + 1, len(models)):
            m0, m1 = models[i], models[j]
            key = f"{m0}|{m1}"
            # Пара сравнивается на днях, где полны обе её модели — независимо
            # от полноты третьей модели.
            matched_pair = [d for d in days if d["pairwise"][key]["max_diff"] is not None]
            ident = sum(1 for d in matched_pair if d["pairwise"][key]["identical"])
            max_diffs = [d["pairwise"][key]["max_diff"] for d in matched_pair]
            max_eq = sum(1 for d in matched_pair if d["pairwise"][key]["max_only_equal"])
            common = [
                (d["pairwise"][key]["errors"][m0], d["pairwise"][key]["errors"][m1])
                for d in matched_pair
                if m0 in d["pairwise"][key]["errors"] and m1 in d["pairwise"][key]["errors"]
            ]
            xs = [a for a, _ in common]
            ys = [b for _, b in common]
            corr = pearson(xs, ys)
            reason = None
            if corr is None:
                reason = pearson_reason(xs, ys) if len(common) >= 2 else "менее двух общих точек для корреляции"
            pair_recorded = [
                d for d in matched_pair
                if d["models"][m0].recorded_by_cutoff and d["models"][m1].recorded_by_cutoff
                and m0 in d["pairwise"][key]["errors"] and m1 in d["pairwise"][key]["errors"]
            ]
            rec = pair_recorded
            corr_rec = pearson([d["pairwise"][key]["errors"][m0] for d in rec],
                               [d["pairwise"][key]["errors"][m1] for d in rec]) if len(rec) >= 2 else None
            arch = [d for d in matched_pair if d not in pair_recorded
                    and m0 in d["pairwise"][key]["errors"] and m1 in d["pairwise"][key]["errors"]]
            corr_arch = pearson([d["pairwise"][key]["errors"][m0] for d in arch],
                                [d["pairwise"][key]["errors"][m1] for d in arch]) if len(arch) >= 2 else None
            pair_summaries.append({
                "m0": m0, "m1": m1,
                "matched_days": len(matched_pair),
                "identical_share": (ident / len(matched_pair)) if matched_pair else None,
                "identical_days": ident,
                "max_only_equal_days": max_eq,
                "max_diff_mean": statistics.fmean(max_diffs) if max_diffs else None,
                "max_diff_median": statistics.median(max_diffs) if max_diffs else None,
                "max_diff_max": max(max_diffs) if max_diffs else None,
                "error_corr_overall": corr,
                "error_corr_recorded": corr_rec,
                "error_corr_archived": corr_arch,
                "pearson_reason": reason,
                "n_common_errors": len(common),
                "n_recorded": len(rec),
                "n_archived": len(arch),
            })

    coverage = {}
    for m in models:
        coverage[m] = {
            "complete": sum(1 for d in days if d["models"][m].complete),
            "recorded_by_cutoff": sum(1 for d in days if d["models"][m].recorded_by_cutoff),
            "missing": sum(1 for d in days if not d["models"][m].complete),
        }

    return {
        "station_id": station_id,
        "timezone": tz_name,
        "point": point,
        "unit": unit,
        "models": models,
        "days_total": len(days),
        "matched_days": len(matched),
        "recorded_both_days": len(both_recorded),
        "actual_missing_days": sum(1 for d in days if d["actual_station"] is None),
        "coverage": coverage,
        "pair_summaries": pair_summaries,
        "days": days,
    }


def load_stations(conn: sqlite3.Connection, station_id: str | None = None) -> list[tuple[str, str]]:
    if station_id:
        rows = conn.execute("SELECT station_id, timezone FROM stations WHERE station_id=?",
                            (station_id,)).fetchall()
    else:
        rows = conn.execute("SELECT station_id, timezone FROM stations ORDER BY station_id").fetchall()
    return [(r["station_id"], r["timezone"]) for r in rows if r["timezone"]]


def load_models(conn: sqlite3.Connection) -> list[str]:
    """Модели, для которых в forecast_values реально есть ряды."""
    rows = conn.execute(
        "SELECT DISTINCT model FROM forecast_values ORDER BY model"
    ).fetchall()
    return [r[0] for r in rows]


def analyze_all(
    conn: sqlite3.Connection,
    *,
    stations: list[str] | None,
    models: list[str],
    start: date,
    end: date,
    run_hour: int = 12,
) -> dict:
    if stations:
        wanted = set(stations)
        station_rows = [(s, z) for s, z in load_stations(conn) if s in wanted]
    else:
        station_rows = load_stations(conn)

    results = []
    for sid, tz in station_rows:
        results.append(analyze_station(
            conn, station_id=sid, tz_name=tz, models=models,
            start=start, end=end, run_hour=run_hour,
        ))

    # Сводка по парам: суммарные доли и средние корреляции (с пометкой, что
    # корреляция по станциям не сводится в одну — указываются средние по станциям).
    pair_keys = []
    for i in range(len(models)):
        for j in range(i + 1, len(models)):
            pair_keys.append((models[i], models[j], f"{models[i]}|{models[j]}"))

    pair_totals = {}
    for m0, m1, key in pair_keys:
        ident_num = 0
        ident_den = 0
        corrs = []
        for s in results:
            for ps in s.get("pair_summaries", []):
                if ps["m0"] == m0 and ps["m1"] == m1:
                    ident_num += ps["identical_days"]
                    ident_den += ps["matched_days"]
                    if ps["error_corr_overall"] is not None:
                        corrs.append(ps["error_corr_overall"])
        pair_totals[key] = {
            "m0": m0, "m1": m1,
            "identical_share": (ident_num / ident_den) if ident_den else None,
            "identical_days": ident_num,
            "matched_days_total": ident_den,
            "mean_error_corr": statistics.fmean(corrs) if corrs else None,
            "n_stations_corr": len(corrs),
        }

    return {
        "stations": results,
        "pair_totals": pair_totals,
        "models": models,
        "available_models": load_models(conn),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "run_hour": run_hour,
    }
