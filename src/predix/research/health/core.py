"""Диагностика сбора данных теневого режима (00 «Общая платформа»).

Читает журнал заданий (job_runs), снимки стаканов (market_snapshots), события,
прогнозы (forecast_runs) и алерты из реальной базы или из демонстрационной
встроенной выборки и показывает:

- сводку по заданиям: старт, успех, частичный результат, зависшее задание,
  ошибки;
- разрывы между успешными запусками (с краями периода) и пороги из конфигурации;
- по каждой станции: событие, доля полных снимков, доля событий с полными
  исходами и записанным к моменту решения прогнозом;
- отдельно — долю событий с полным прогнозом, записанным к моменту решения.

Данные не записываются: база открывается только для чтения.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from ...ingestion.shadow import (
    ShadowSeries,
    ShadowConfig,
    load_shadow_config,
    moment_datetimes,
)
from ...models.mvp import archive_run
from ...audit.timeutil import iso_utc, parse_utc

DEFAULT_JOBS = ("intraday", "prices", "daily-cities", "daily")

# Ожидаемая частота запуска заданий (в минутах). При дневном задании — 24 ч.
EXPECTED_INTERVAL_MINUTES = {
    "intraday": 5,
    "prices": 5,
    "daily-cities": 24 * 60,
    "daily": 24 * 60,
}


# --------------------------------------------------------------------------- настройки

def load_shadow_settings(path: str | Path) -> ShadowConfig:
    """Загрузить действующие настройки теневого режима (старт планировщика)."""
    return load_shadow_config(path)


def load_go_no_go_thresholds(path: str | Path | None = None) -> dict:
    """Порог допуска разрывов из configs/go_no_go.yaml (data_quality)."""
    if path is None:
        return {}
    p = Path(path)
    if not p.exists():
        return {}
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    dq = data.get("data_quality") or {}
    return {
        "max_intraday_gap_minutes": dq.get("max_intraday_gap_minutes"),
        "min_share_events_with_actual": dq.get("min_share_events_with_actual"),
        "min_share_events_with_forecast": dq.get("min_share_events_with_forecast"),
        "min_share_events_with_market_price": dq.get("min_share_events_with_market_price"),
        "max_observation_lag_minutes": dq.get("max_observation_lag_minutes"),
        "max_price_asof_gap_minutes": dq.get("max_price_asof_gap_minutes"),
    }


# --------------------------------------------------------------------------- чтение

def open_readonly(db_path: str | Path) -> sqlite3.Connection:
    p = Path(db_path)
    if not p.exists():
        raise FileNotFoundError(f"database not found: {p}")
    uri = "file:" + str(p.resolve()).replace("\\", "/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_bound(value: str | None, default: datetime) -> datetime:
    if not value:
        return default
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


# --------------------------------------------------------------------------- сводка

@dataclass
class Gap:
    start: str
    end: str
    minutes: float
    kind: str  # 'between' | 'edge-start' | 'edge-end'
    flagged: bool


def _gap_list(times: list[datetime], edges: tuple[datetime | None, datetime | None], threshold_minutes: float | None) -> list[Gap]:
    """Интервалы между успешными запусками с краями периода.

    edges: (граница начала периода, граница конца периода). Края добавляются только
    если между ними и ближайшим успешным запуском есть разрыв.
    """
    times = sorted(times)
    if not times:
        return []
    gaps: list[Gap] = []
    start_bound, end_bound = edges
    if start_bound is not None and times[0] > start_bound:
        m = (times[0] - start_bound).total_seconds() / 60.0
        if m > 0:
            gaps.append(Gap(_iso(start_bound), _iso(times[0]), m, "edge-start", threshold_minutes is not None and m > threshold_minutes))
    for a, b in zip(times, times[1:]):
        m = (b - a).total_seconds() / 60.0
        if m > 0:
            gaps.append(Gap(_iso(a), _iso(b), m, "between", threshold_minutes is not None and m > threshold_minutes))
    if end_bound is not None and times[-1] < end_bound:
        m = (end_bound - times[-1]).total_seconds() / 60.0
        if m > 0:
            gaps.append(Gap(_iso(times[-1]), _iso(end_bound), m, "edge-end", threshold_minutes is not None and m > threshold_minutes))
    return gaps


def alerts_summary(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[dict]:
    """Алерты заданий за период: счётчики по виду и последние сообщения."""
    try:
        rows = conn.execute(
            "SELECT job_name, kind, message, details_json, created_at FROM job_alerts "
            "WHERE created_at>=? AND created_at<? ORDER BY created_at",
            (_iso(start), _iso(end)),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    by_key: dict[str, dict] = {}
    for r in rows:
        kind_key = f"{r['job_name']}:{r['kind']}"
        entry = by_key.setdefault(kind_key, {"job_name": r["job_name"], "kind": r["kind"], "count": 0, "latest": None})
        entry["count"] += 1
        entry["latest"] = {"message": r["message"], "created_at": r["created_at"]}
    return list(by_key.values())


def station_task_rows(conn: sqlite3.Connection, start: datetime, end: datetime, station_id: str) -> dict:
    """Сводка по станции за период: события, снимки, прогнозы."""
    events = conn.execute(
        "SELECT event_id, end_at, outcomes_count FROM events WHERE station_id=? AND end_at IS NOT NULL",
        (station_id,),
    ).fetchall()
    relevant: list[dict] = []
    for ev in events:
        end_dt = parse_utc(ev["end_at"])
        if end_dt is None or not (start <= end_dt < end):
            continue
        relevant.append({"event_id": ev["event_id"], "end_dt": end_dt, "outcomes_count": ev["outcomes_count"]})

    missing_outcome_events = 0
    full_snapshot_events = 0
    per_event = []
    full_ts: list[datetime] = []
    for ev in relevant:
        outcomes = conn.execute(
            "SELECT DISTINCT outcome_id FROM market_snapshots WHERE event_id=? AND fetched_at>=? AND fetched_at<?",
            (ev["event_id"], _iso(start), _iso(end)),
        ).fetchall()
        outcomes = {r["outcome_id"] for r in outcomes}
        expected = ev["outcomes_count"] or 0
        if expected and len(outcomes) < expected:
            missing_outcome_events += 1
        full_rows = conn.execute(
            "SELECT fetched_at FROM market_snapshots WHERE event_id=? AND snapshot_kind='full' "
            "AND fetched_at>=? AND fetched_at<?",
            (ev["event_id"], _iso(start), _iso(end)),
        ).fetchall()
        if full_rows:
            full_snapshot_events += 1
            full_ts.extend(parse_utc(r["fetched_at"]) for r in full_rows if parse_utc(r["fetched_at"]))
        per_event.append({
            "event_id": ev["event_id"],
            "outcomes_expected": expected,
            "outcomes_seen": len(outcomes),
            "full_snapshots": len(full_rows),
        })

    intervals = _gap_list(sorted(full_ts), (None, None), None)
    interval_values = [g.minutes for g in intervals]
    full_snapshot_gap_max = max(interval_values) if interval_values else None
    last_ts = max(full_ts) if full_ts else None
    last_full_gap_minutes = None
    if last_ts is not None:
        last_full_gap_minutes = round((end - last_ts).total_seconds() / 60.0, 1)

    return {
        "station_id": station_id,
        "events_in_period": len(relevant),
        "missing_outcome_events": missing_outcome_events,
        "full_snapshot_events": full_snapshot_events,
        "snapshot_events_with_full": len({e["event_id"] for e in per_event if e["full_snapshots"]}),
        "full_snapshots_total": len(full_ts),
        "full_snapshot_gap_max_minutes": full_snapshot_gap_max,
        "last_full_snapshot_at": _iso(last_ts) if last_ts else None,
        "last_full_snapshot_age_minutes": last_full_gap_minutes,
        "events": per_event,
    }


def eve_run_for(event_day, tz_name: str, run_hour: int = 12) -> str:
    """Номинальный выпуск «накануне» (UTC-ISO) для локального дня события.

    Совпадает с логикой записи (ingestion.forecasts.ingest_eve_forecasts →
    models.mvp.archive_run): последний выпуск run_hour UTC до местного полудня D-1.
    """
    return iso_utc(archive_run(event_day, tz_name, run_hour))


def forecast_share(conn, station_id, lat, lon, tz_name, cfg, start, end) -> dict:
    """Доля событий, у которых прогноз на день события записан до момента решения.

    «Полный» = обе модели из конфига записаны (forecast_runs) для точки станции.
    «К моменту решения» — к последнему моменту решения из конфига, не позже end_at.
    Проверяется именно выпуск «накануне» для локального дня события
    (eve_run_for: последний 12Z UTC до местного полудня D-1), а не самый ранний
    ingested_at по точке: иначе более старый выпуск другого дня ложно засчитывался
    бы как своевременный для будущих событий.
    """
    models = tuple(cfg.forecast_models or ())
    tz = ZoneInfo(tz_name)
    events = conn.execute(
        "SELECT event_id, end_at FROM events WHERE station_id=? AND end_at IS NOT NULL",
        (station_id,),
    ).fetchall()
    total = 0
    covered = 0
    late = 0
    missing = 0
    per_event = []
    point = f"{lat},{lon}"
    run_rows = conn.execute(
        "SELECT model, ingested_at, run_time FROM forecast_runs WHERE location_key=?",
        (point,),
    ).fetchall()
    # (model, run_time UTC-ISO) -> самое раннее ingested_at
    by_run_model: dict[tuple[str, str], datetime] = {}
    for r in run_rows:
        ts = parse_utc(r["ingested_at"])
        rt = parse_utc(r["run_time"])
        if ts is None or rt is None:
            continue
        key = (r["model"], iso_utc(rt))
        cur = by_run_model.get(key)
        if cur is None or ts < cur:
            by_run_model[key] = ts

    for ev in events:
        end_dt = parse_utc(ev["end_at"])
        if end_dt is None or not (start <= end_dt < end):
            continue
        total += 1
        event_day = end_dt.astimezone(tz).date()
        if not models:
            missing += 1
            per_event.append({
                "event_id": ev["event_id"], "status": "missing", "event_day": event_day.isoformat(),
                "decision_at": None, "eve_run_time": None, "ready_at": None, "lag_minutes": None,
            })
            continue
        moments = moment_datetimes(event_day, tz_name, cfg.decision_moments_local)
        moments = [m for m in moments if m <= end_dt]
        if not moments:
            # Нет момента решения до конца события — считаем как «нет решения».
            per_event.append({
                "event_id": ev["event_id"], "status": "no_decision_moment", "event_day": event_day.isoformat(),
                "decision_at": None, "eve_run_time": None, "ready_at": None, "lag_minutes": None,
            })
            missing += 1
            continue
        m = moments[-1]  # последний момент решения до события (для этих дней T-1 18:00)
        run_iso = eve_run_for(event_day, tz_name, 12)
        ingestions: list[datetime] = []
        missing_models: list[str] = []
        for model in models:
            ts = by_run_model.get((model, run_iso))
            if ts is None:
                missing_models.append(model)
            else:
                ingestions.append(ts)
        if missing_models:
            missing += 1
            per_event.append({
                "event_id": ev["event_id"], "status": "missing", "event_day": event_day.isoformat(),
                "decision_at": _iso(m), "eve_run_time": run_iso, "ready_at": None, "lag_minutes": None,
                "missing_models": missing_models,
            })
            continue
        ready = max(ingestions)  # полный прогноз готов, когда записаны обе модели
        lag = (ready - m).total_seconds() / 60.0
        entry = {
            "event_id": ev["event_id"],
            "status": "on_time" if ready <= m else "late",
            "event_day": event_day.isoformat(),
            "decision_at": _iso(m),
            "eve_run_time": run_iso,
            "ready_at": _iso(ready),
            "lag_minutes": round(lag, 1),
        }
        if ready <= m:
            covered += 1
        else:
            late += 1
        per_event.append(entry)

    return {
        "decision_moments_local": list(cfg.decision_moments_local),
        "eve_run_hour_utc": 12,
        "models": models,
        "events_total": total,
        "covered": covered,
        "late": late,
        "missing": missing,
        "share_on_time": (covered / total) if total else None,
        "share_with_any_forecast": ((covered + late) / total) if total else None,
        "events": per_event,
    }


# --------------------------------------------------------------------------- сборка

def build_report(
    conn: sqlite3.Connection,
    *,
    start: datetime,
    end: datetime,
    shadow: ShadowConfig,
    go_no_go: dict | None = None,
    source_label: str = "real",
    now: datetime | None = None,
) -> dict:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    thresholds = go_no_go or {}
    intraday_gap_threshold = thresholds.get("max_intraday_gap_minutes")

    # --- журнал заданий
    job_names = [j for j in DEFAULT_JOBS if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='job_runs'"
    ).fetchone()]
    jobs_out = []
    all_runs = []
    for job_name in job_names:
        rows = conn.execute(
            "SELECT * FROM job_runs WHERE job_name=? AND started_at>=? AND started_at<? ORDER BY started_at",
            (job_name, _iso(start), _iso(end)),
        ).fetchall()
        runs = [dict(r) for r in rows]
        all_runs.extend(runs)
        success = [r for r in runs if r["status"] == "success"]
        partial = [r for r in runs if r["status"] == "partial"]
        failed = [r for r in runs if r["status"] == "failed"]
        running = [r for r in runs if r["status"] == "RUNNING"]
        success_times = []
        for r in success:
            ts = parse_utc(r["finished_at"]) or parse_utc(r["started_at"])
            if ts:
                success_times.append(ts)
        stale_threshold = _stale_threshold(job_name, shadow, thresholds)
        gaps = _gap_list(success_times, (start, end), stale_threshold)
        durations = []
        for r in runs:
            s = parse_utc(r["started_at"]); f = parse_utc(r["finished_at"])
            if s and f:
                durations.append((f - s).total_seconds() / 60.0)
        jobs_out.append({
            "job_name": job_name,
            "started": len(runs),
            "success": len(success),
            "partial": len(partial),
            "failed": len(failed),
            "running": len(running),
            "expected_interval_minutes": EXPECTED_INTERVAL_MINUTES.get(job_name),
            "stale_threshold_minutes": stale_threshold,
            "duration_minutes_mean": (sum(durations) / len(durations)) if durations else None,
            "duration_minutes_max": max(durations) if durations else None,
            "gaps": [
                {"start": g.start, "end": g.end, "minutes": round(g.minutes, 1),
                 "kind": g.kind, "flagged": g.flagged}
                for g in gaps
            ],
            "flagged_gaps": sum(1 for g in gaps if g.flagged),
            "errors": [r["error"] for r in (failed + partial) if r.get("error")][:5],
        })

    # --- станции (KLGA первым, затем остальные по набору конфига)
    stations = []
    for s in shadow.series:
        stations.append(s.station)
    order = [s for s in stations if s.station_id == "KLGA"] + [s for s in stations if s.station_id != "KLGA"]

    station_out = []
    for st in order:
        rows = station_task_rows(conn, start, end, st.station_id)
        fc = forecast_share(conn, st.station_id, st.latitude, st.longitude, st.timezone, shadow, start, end)
        rows.update({
            "timezone": st.timezone,
            "series_ids": [str(s.series_id) for s in shadow.series if s.station.station_id == st.station_id],
            "forecast": fc,
        })
        station_out.append(rows)

    alerts = alerts_summary(conn, start, end)

    return {
        "source_label": source_label,
        "now": _iso(now),
        "period": {"start": _iso(start), "end": _iso(end)},
        "thresholds": {
            "intraday_stale_minutes": shadow.intraday_stale_minutes,
            "prices_stale_minutes": shadow.prices_stale_minutes,
            "full_every_minutes": shadow.full_every_minutes,
            "decision_window_minutes": shadow.decision_window_minutes,
            "max_intraday_gap_minutes": intraday_gap_threshold,
        },
        "jobs": jobs_out,
        "stations": station_out,
        "alerts": alerts,
        "counts": {
            "events_in_period": sum(s["events_in_period"] for s in station_out),
            "events_with_missing_outcomes": sum(s["missing_outcome_events"] for s in station_out),
            "events_with_full_snapshots": sum(s["full_snapshot_events"] for s in station_out),
            "total_runs": len(all_runs),
            "total_alerts": sum(a["count"] for a in alerts),
        },
    }


def _stale_threshold(job_name, shadow, thresholds):
    if job_name == "intraday":
        tr = thresholds.get("max_intraday_gap_minutes")
        return tr if tr is not None else shadow.intraday_stale_minutes
    if job_name == "prices":
        return shadow.prices_stale_minutes
    if job_name in ("daily-cities", "daily"):
        return 24 * 60
    return shadow.intraday_stale_minutes


def report_text(report: dict) -> str:
    """Текстовый вывод отчёта (детерминирован: без временных меток поколения)."""
    lines: list[str] = []
    p = report["period"]
    counts = report["counts"]
    lines.append("# Диагностика сбора данных — теневой режим")
    lines.append("")
    lines.append(f"Источник: {report['source_label']} · период UTC: {p['start']} .. {p['end']}")
    lines.append("")
    if counts["total_runs"] == 0 and counts["events_in_period"] == 0:
        lines.append("Статус: нет данных за период.")
        lines.append("")
        lines.append("Период пустой — статистика не собирается, это не ошибка запуска.")
        return "\n".join(lines)
    lines.append("## Задания")
    lines.append("")
    lines.append("| Job | Started | Success | Partial | Failed | Running | Dur mean/max (min) | Gaps (flagged) | Errors |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for j in report["jobs"]:
        dur = f"{j['duration_minutes_mean']:.1f}/{j['duration_minutes_max']:.1f}" if j["duration_minutes_mean"] is not None else "-"
        errors = "; ".join(j["errors"][:2]) or "-"
        gap_cell = f"{len(j['gaps'])} ({j['flagged_gaps']})" if j["gaps"] else "0"
        lines.append(f"| {j['job_name']} | {j['started']} | {j['success']} | {j['partial']} | {j['failed']} | {j['running']} | {dur} | {gap_cell} | {errors} |")
    lines.append("")
    lines.append("## Разрывы между успешными запусками")
    lines.append("")
    any_gap = False
    for j in report["jobs"]:
        if not j["gaps"]:
            continue
        any_gap = True
        lines.append(f"**{j['job_name']}** (порог {j['stale_threshold_minutes']} мин):")
        for g in j["gaps"]:
            mark = " ⚠" if g["flagged"] else ""
            lines.append(f"- {g['start']} → {g['end']} · {g['minutes']:.1f} мин · {g['kind']}{mark}")
        lines.append("")
    if not any_gap:
        lines.append("Разрывов нет.")
        lines.append("")
    lines.append("## Алерты заданий")
    lines.append("")
    alerts = report.get("alerts") or []
    if not alerts:
        lines.append("Алертов за период нет.")
    else:
        for a in alerts:
            lines.append(f"- {a['job_name']} / {a['kind']} · {a['count']}× · последнее: {a['latest']['created_at'] if a['latest'] else '-'}")
    lines.append("")
    lines.append("## Станции")
    lines.append("")
    lines.append("| Station | Events | Full snapshots | Missing outcomes | Staleness (min) | Forecast on time | Forecast late | No forecast |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for s in report["stations"]:
        fc = s["forecast"]
        share = f"{fc['share_on_time']*100:.0f}%" if fc["share_on_time"] is not None else "-"
        st = f"{s['last_full_snapshot_age_minutes']:.1f}" if s.get("last_full_snapshot_age_minutes") is not None else "-"
        lines.append(
            f"| {s['station_id']} | {s['events_in_period']} | {s['full_snapshot_events']} | {s['missing_outcome_events']} | {st} | {share} ({fc['covered']}/{fc['events_total']}) | {fc['late']} | {fc['missing']} |"
        )
    lines.append("")
    lines.append("## Своевременность прогноза (выпуск «накануне» к последнему моменту решения)")
    lines.append("")
    lines.append("| Station | Event day (local) | Decision (≤ end) | Eve run (12Z UTC) | Ready at | Lag (min) | Status |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    any_fc = False
    for s in report["stations"]:
        for ev in s["forecast"]["events"]:
            any_fc = True
            lag = f"{ev['lag_minutes']:.1f}" if ev.get("lag_minutes") is not None else "-"
            lines.append(
                f"| {s['station_id']} | {ev.get('event_day') or '-'} | {ev.get('decision_at') or '-'} | "
                f"{ev.get('eve_run_time') or '-'} | {ev.get('ready_at') or '-'} | {lag} | {ev.get('status')} |"
            )
    if not any_fc:
        lines.append("| - | - | - | - | - | - | нет событий |")
    lines.append("")
    lines.append("Lag > 0 — полный прогноз записан после момента решения; Lag < 0 — запас до решения.")
    lines.append("")
    lines.append("## Снимки полного стакана по станциям")
    lines.append("")
    for s in report["stations"]:
        lines.append(f"- {s['station_id']}: {s['full_snapshots_total']} full snapshots, "
                    f"events с full: {s['full_snapshot_events']}/{s['events_in_period']}, "
                    f"max gap: {s['full_snapshot_gap_max_minutes'] if s['full_snapshot_gap_max_minutes'] is not None else '-'} мин")
    lines.append("")
    lines.append("## Итог")
    lines.append("")
    lines.append(f"Событий в периоде: {counts['events_in_period']} · "
                 f"с неполным набором исходов: {counts['events_with_missing_outcomes']} · "
                 f"с полным снимком: {counts['events_with_full_snapshots']} · "
                 f"запусков: {counts['total_runs']}")
    return "\n".join(lines)
