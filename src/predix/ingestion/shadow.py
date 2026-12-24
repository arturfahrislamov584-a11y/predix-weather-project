"""Теневой режим (спринт 5 плана v2): регулярная запись стаканов, сделок, наблюдений и цен as_of.

Задания идемпотентны по слоту времени (`job_runs`): повторный запуск в том же 5-минутном слоте
после успеха пропускается. Стаканы пишутся в двух режимах: BBO (лучшие цены + top-N уровней)
каждые 5 минут и полный стакан каждые `full_every_minutes` минут и в окнах вокруг моментов решения.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from ..audit.http import HttpClient
from ..audit.polymarket import (
    fetch_book,
    fetch_price_history,
    fetch_series_events,
    fetch_trades,
    summarize_event,
)
from ..audit.timeutil import iso_utc, parse_utc
from ..domain.models import ResolutionProfile, Station
from ..rules.loader import load_station
from ..storage.registry import Registry
from .contracts import ingest_contracts
from .forecasts import ingest_eve_forecasts
from .observations import ingest_daily_actuals, ingest_observations

DEFAULT_MOMENTS = ("T-1 12:00", "T-1 18:00", "T 08:00", "T 12:00")
_MOMENT_RE = re.compile(r"^T(?:\s*([+-]\s*\d+))?\s+(\d{1,2}):(\d{2})$")


@dataclass(frozen=True)
class ShadowSeries:
    series_id: int
    station: Station


@dataclass(frozen=True)
class ShadowConfig:
    series: list[ShadowSeries]
    bbo_levels: int = 5
    full_every_minutes: int = 30
    decision_moments_local: tuple[str, ...] = DEFAULT_MOMENTS
    prices_moments_local: tuple[str, ...] = DEFAULT_MOMENTS
    decision_window_minutes: int = 15
    trades_limit: int = 200
    prices_lookback_minutes: int = 30
    intraday_stale_minutes: int = 15
    prices_stale_minutes: int = 45
    forecast_models: tuple[str, ...] = ()
    # Час местного времени станции, в течение которого prices дозаписывает выпуск «накануне»
    # на завтра (цель local.date()+1). 17 — час перед моментом решения T-1 18:00.
    forecast_retry_hour_local: int = 11


def load_shadow_config(path: str | Path) -> ShadowConfig:
    """Загрузить configs/shadow.yaml; пути станций считаются от корня проекта."""
    path = Path(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    root = path.resolve().parent.parent
    series: list[ShadowSeries] = []
    for item in data.get("series") or []:
        st_path = Path(item["station"])
        if not st_path.is_absolute():
            st_path = root / st_path
        series.append(ShadowSeries(series_id=int(item["series_id"]), station=load_station(st_path)))
    intraday = data.get("intraday") or {}
    prices = data.get("prices") or {}
    alerts = data.get("alerts") or {}
    return ShadowConfig(
        series=series,
        forecast_models=tuple(prices.get("forecast_models") or ()),
        bbo_levels=int(intraday.get("bbo_levels", 5)),
        full_every_minutes=int(intraday.get("full_every_minutes", 30)),
        decision_moments_local=tuple(intraday.get("decision_moments_local") or DEFAULT_MOMENTS),
        prices_moments_local=tuple(prices.get("moments_local") or DEFAULT_MOMENTS),
        decision_window_minutes=int(intraday.get("decision_window_minutes", 15)),
        trades_limit=int(intraday.get("trades_limit", 200)),
        prices_lookback_minutes=int(prices.get("lookback_minutes", 30)),
        forecast_retry_hour_local=int(prices.get("forecast_retry_hour_local", 11)),
        intraday_stale_minutes=int(alerts.get("intraday_stale_minutes", 15)),
        prices_stale_minutes=int(alerts.get("prices_stale_minutes", 45)),
    )


# --- время ------------------------------------------------------------------
def parse_moment(spec: str) -> tuple[int, int, int]:
    """'T-1 12:00' -> (-1, 12, 0); 'T 08:00' -> (0, 8, 0)."""
    m = _MOMENT_RE.match(str(spec).strip())
    if not m:
        raise ValueError(f"bad decision moment spec: {spec!r} (expected 'T-1 HH:MM' or 'T HH:MM')")
    offset = int(m.group(1).replace(" ", "")) if m.group(1) else 0
    return offset, int(m.group(2)), int(m.group(3))


def local_moment(event_day: date, tz_name: str, spec: str) -> datetime:
    """Локальный момент относительно дня события (с учётом пояса и перехода времени)."""
    offset, hour, minute = parse_moment(spec)
    tz = ZoneInfo(tz_name)
    return datetime.combine(event_day + timedelta(days=offset), dtime(hour, minute), tzinfo=tz)


def moment_datetimes(event_day: date, tz_name: str, specs) -> list[datetime]:
    """UTC-моменты решения для локального дня события."""
    return [local_moment(event_day, tz_name, s).astimezone(timezone.utc) for s in specs]


def intraday_slot(now: datetime, minutes: int = 5) -> str:
    """Ключ слота: время UTC, округлённое вниз до 5 минут."""
    utc = now.astimezone(timezone.utc)
    floored = utc.replace(minute=(utc.minute // minutes) * minutes, second=0, microsecond=0)
    return floored.strftime("%Y-%m-%dT%H:%MZ")


def _is_full_slot(now: datetime, full_every_minutes: int) -> bool:
    utc = now.astimezone(timezone.utc)
    return (utc.minute % full_every_minutes) < 5


# --- вспомогательное --------------------------------------------------------
def _station_profile(registry: Registry, station_id: str) -> tuple[str, int] | None:
    row = registry.conn.execute(
        "SELECT profile_id, version FROM resolution_profiles WHERE station_id=? "
        "ORDER BY version DESC LIMIT 1",
        (station_id,),
    ).fetchone()
    return (row["profile_id"], row["version"]) if row else None


def _upsert_open_event(
    registry: Registry, raw: dict, event: dict, *, series_id: int, station_id: str,
    profile: tuple[str, int] | None,
) -> str | None:
    """Обновить открытое событие в реестре, чтобы цены/решения видели свежие рынки."""
    if profile is None:
        return None
    payload = dict(event)
    payload["series_id"] = str(series_id)
    payload["series_slug"] = raw.get("seriesSlug")
    key, _ = registry.upsert_event(
        payload, station_id=station_id, profile_id=profile[0], profile_version=profile[1],
    )
    registry.upsert_outcomes(key, event["markets"])
    return key


def check_job_alerts(
    registry: Registry, *, now: datetime, job_name: str, stale_minutes: int,
) -> list[dict]:
    """Алерт missed_run, если последний успешный запуск старше порога (один на эпизод)."""
    last = registry.last_successful_job(job_name)
    if last is None:
        return []
    finished = last["finished_at"] or last["started_at"]
    last_dt = parse_utc(finished)
    if last_dt is None:
        return []
    age_min = (now - last_dt).total_seconds() / 60.0
    if age_min <= stale_minutes:
        return []
    if registry.has_alert_since(job_name, "missed_run", finished):
        return []
    message = (
        f"{job_name}: нет успешного запуска {age_min:.0f} мин "
        f"(порог {stale_minutes} мин; последний успех {finished})"
    )
    alert_id = registry.record_job_alert(
        job_name, "missed_run", message,
        {"last_success_at": finished, "age_minutes": round(age_min, 1),
         "threshold_minutes": stale_minutes},
    )
    return [{"alert_id": alert_id, "job_name": job_name, "kind": "missed_run", "message": message}]


# --- job intraday -----------------------------------------------------------
def run_intraday(
    registry: Registry,
    client: HttpClient,
    cfg: ShadowConfig,
    *,
    now: datetime | None = None,
    iem_client: HttpClient | None = None,
    collect_observations: bool = True,
    clock=None,
) -> dict:
    """Один запуск теневого сбора: открытые события серий → стаканы (BBO/полный), сделки, наблюдения."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    clock = clock or (lambda: datetime.now(timezone.utc))
    slot = intraday_slot(now)
    prev = registry.get_job_run("intraday", slot)
    if prev and prev["status"] == "success":
        return {"status": "skipped", "job": "intraday", "run_key": slot, "reason": "already success"}
    # Interrupted processes cannot close their run. Keep the original start and slot.
    stale = iso_utc(datetime.now(timezone.utc) - timedelta(minutes=30))
    expired = registry.conn.execute(
        "UPDATE job_runs SET status='failed', error='timeout: no completion after 30 min' "
        "WHERE job_name='intraday' AND status='RUNNING' AND started_at<?", (stale,)
    ).rowcount
    registry.start_job("intraday", slot)
    alerts = check_job_alerts(
        registry, now=now, job_name="intraday", stale_minutes=cfg.intraday_stale_minutes,
    )
    counters = {
        "series": 0, "events": 0, "snapshots_bbo": 0, "snapshots_full": 0,
        "snapshots_failed": 0, "trades_new": 0, "errors": 0,
    }
    errors: list[str] = []
    counters["expired_runs"] = expired
    full_slot = _is_full_slot(now, cfg.full_every_minutes)
    status = "success"

    try:
        if collect_observations and iem_client is not None:
            obs = {"new": 0, "unchanged": 0, "revised": 0, "errors": 0}
            for s in cfg.series:
                tz = ZoneInfo(s.station.timezone)
                today_local = now.astimezone(tz).date()
                try:
                    res = ingest_observations(
                        registry, iem_client,
                        station_code=s.station.external_ids.get("iem") or s.station.station_id,
                        station_id=s.station.station_id, timezone_name=s.station.timezone,
                        start=today_local, end=today_local,
                    )
                except Exception as exc:  # noqa: BLE001
                    obs["errors"] += 1
                    errors.append(f"iem {s.station.station_id}: {type(exc).__name__}: {exc}")
                    continue
                if res.get("errors"):
                    errors.append(f"iem {s.station.station_id}: observation request failed")
                for k in ("new", "unchanged", "revised", "errors"):
                    obs[k] += int(res.get(k, 0))
            counters["observations"] = obs

        for s in cfg.series:
            try:
                open_raw = fetch_series_events(client, s.series_id, closed=False, max_events=10)
            except Exception as exc:  # noqa: BLE001 - сбой серии не валит весь запуск
                counters["errors"] += 1
                errors.append(f"series {s.series_id}: {type(exc).__name__}: {exc}")
                continue
            events = []
            for raw in open_raw:
                ev = summarize_event(raw)
                end_dt = parse_utc(ev.get("end_date"))
                # endDate encodes the contract date, not the actual close.
                if raw.get("closed") or (end_dt and end_dt.date() < now.astimezone(ZoneInfo(s.station.timezone)).date()):
                    continue
                events.append((raw, ev, end_dt))
            if not events:
                continue
            counters["series"] += 1
            profile = _station_profile(registry, s.station.station_id)
            for raw, ev, end_dt in events:
                event_key = f"polymarket:{ev['event_id']}"
                try:
                    _upsert_open_event(
                        registry, raw, ev, series_id=s.series_id,
                        station_id=s.station.station_id, profile=profile,
                    )
                except Exception as exc:  # noqa: BLE001
                    counters["errors"] += 1
                    errors.append(f"event {ev['event_id']}: {type(exc).__name__}: {exc}")
                counters["events"] += 1
                full = full_slot
                if not full and end_dt is not None:
                    moments = moment_datetimes(end_dt.date(), s.station.timezone, cfg.decision_moments_local)
                    full = any(
                        abs((now - m).total_seconds()) <= cfg.decision_window_minutes * 60 for m in moments
                    )
                kind = "full" if full else "bbo"
                # Parallel HTTP only. SQLite writes stay on the calling thread.
                jobs = {}
                workers = 1 if getattr(client, "min_interval", 0) else 6
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    for market in ev["markets"]:
                        for key in ("token_yes", "token_no", "condition_id"):
                            token = market.get(key)
                            if not token:
                                continue
                            request = fetch_trades if key == "condition_id" else fetch_book
                            kwargs = {"limit": cfg.trades_limit} if key == "condition_id" else {}
                            local = copy(client) if workers > 1 else client
                            if local is not client:
                                local.responses = []
                            jobs[key, token] = (local, pool.submit(request, local, token, **kwargs))
                for local, _ in jobs.values():
                    if local is not client:
                        client.responses.extend(local.drain_responses())
                # Whole event is usable only after all responses arrived.
                fetched_at = iso_utc(clock())
                for m in ev["markets"]:
                    outcome_id = str(m["market_id"])
                    for side, token in (("YES", m.get("token_yes")), ("NO", m.get("token_no"))):
                        if not token:
                            continue
                        try:
                            book = jobs["token_" + side.lower(), token][1].result()
                        except Exception as exc:  # noqa: BLE001
                            counters["snapshots_failed"] += 1
                            errors.append(f"book {token}: {type(exc).__name__}: {exc}")
                            continue
                        if not full:
                            book = {
                                **book,
                                "bids": book["bids"][: cfg.bbo_levels],
                                "asks": book["asks"][: cfg.bbo_levels],
                            }
                        new = registry.upsert_market_snapshot(
                            event_id=event_key, outcome_id=outcome_id, token_id=token, side=side,
                            book=book, fetched_at=fetched_at, snapshot_kind=kind,
                        )
                        counters["snapshots_full" if full else "snapshots_bbo"] += new
                    if m.get("condition_id"):
                        try:
                            trades = jobs["condition_id", m["condition_id"]][1].result()
                        except Exception as exc:  # noqa: BLE001
                            errors.append(f"trades {m['condition_id']}: {type(exc).__name__}: {exc}")
                            trades = []
                        counters["trades_new"] += registry.insert_trades(trades, event_id=event_key)

        for resp in client.drain_responses():
            registry.register_raw(resp, source="polymarket", product="shadow_intraday")
        counters["errors"] = max(len(errors), counters["errors"], counters.get("observations", {}).get("errors", 0))
        if counters["errors"] or counters["snapshots_failed"]:
            status = "partial"
    except KeyboardInterrupt:
        registry.finish_job("intraday", slot, "failed", counters, "Interrupted")
        raise
    except Exception as exc:  # noqa: BLE001 - фиксируем сбой задания в job_runs
        status = "failed"
        errors.append(f"{type(exc).__name__}: {exc}")
        registry.record_job_alert("intraday", "failed_run", f"intraday {slot}: {type(exc).__name__}: {exc}")

    registry.finish_job("intraday", slot, status, counters, "; ".join(errors[:5]) or None)
    return {
        "status": status, "job": "intraday", "run_key": slot, "counters": counters,
        "errors": errors[:20], "alerts": alerts,
    }


# --- job prices -------------------------------------------------------------
def run_prices_job(
    registry: Registry,
    client: HttpClient,
    cfg: ShadowConfig,
    *,
    now: datetime | None = None,
) -> dict:
    """Записать цены `as_of` для моментов решения, наступивших в последние lookback_minutes.

    Работает по событиям в реестре (их обновляет job intraday и ingest contracts); моменты —
    T-1 12:00, T-1 18:00, T 08:00, T 12:00 по локальному времени станции.
    """
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    slot = intraday_slot(now)
    prev = registry.get_job_run("prices", slot)
    if prev and prev["status"] == "success":
        return {"status": "skipped", "job": "prices", "run_key": slot, "reason": "already success"}
    registry.start_job("prices", slot)
    alerts = check_job_alerts(
        registry, now=now, job_name="prices", stale_minutes=cfg.prices_stale_minutes,
    )
    counters = {
        "series": 0, "moments_due": 0, "events": 0, "points_new": 0,
        "points_missing": 0, "errors": 0,
    }
    errors: list[str] = []
    fetched_at = iso_utc(now)
    lookback = timedelta(minutes=cfg.prices_lookback_minutes)
    status = "success"

    try:
        for s in cfg.series:
            rows = registry.conn.execute(
                "SELECT event_id, end_at FROM events WHERE station_id=? AND end_at IS NOT NULL",
                (s.station.station_id,),
            ).fetchall()
            touched = False
            for ev in rows:
                end_dt = parse_utc(ev["end_at"])
                if end_dt is None or abs((end_dt - now).total_seconds()) > 3 * 86400:
                    continue
                moments = moment_datetimes(end_dt.date(), s.station.timezone, cfg.prices_moments_local)
                for m in moments:
                    if not (m <= now <= m + lookback):
                        continue
                    as_of_iso = iso_utc(m)
                    # A partial previous attempt must not suppress the missing outcomes.
                    outcomes = registry.conn.execute(
                        "SELECT o.outcome_id, o.token_yes FROM outcomes o "
                        "WHERE o.event_id=? AND o.token_yes IS NOT NULL AND NOT EXISTS ("
                        "SELECT 1 FROM market_price_points p WHERE p.event_id=o.event_id "
                        "AND p.outcome_id=o.outcome_id AND p.as_of=?) ORDER BY o.sort_order",
                        (ev["event_id"], as_of_iso),
                    ).fetchall()
                    if not outcomes:
                        continue
                    counters["moments_due"] += 1
                    counters["events"] += 1
                    touched = True
                    as_of_ts = int(m.timestamp())
                    for o in outcomes:
                        try:
                            ph = fetch_price_history(client, o["token_yes"], as_of=as_of_ts)
                        except Exception as exc:  # noqa: BLE001
                            counters["points_missing"] += 1
                            errors.append(f"history {o['token_yes']}: {type(exc).__name__}: {exc}")
                            continue
                        data = ph.get("data", []) if isinstance(ph, dict) else []
                        if not data:
                            counters["points_missing"] += 1
                            continue
                        point = data[0]
                        raw_sha = client.responses[-1].sha256 if client.responses else None
                        counters["points_new"] += registry.upsert_price_point(
                            token_id=o["token_yes"], event_id=ev["event_id"],
                            outcome_id=o["outcome_id"], as_of=as_of_iso,
                            ts=point.get("timestamp"), price=str(point.get("price")),
                            resolution_seconds=point.get("resolution_seconds"),
                            fetched_at=fetched_at, raw_sha256=raw_sha,
                        )
            if touched:
                counters["series"] += 1
        for resp in client.drain_responses():
            registry.register_raw(resp, source="polymarket", product="shadow_prices")

        # The daily backfill (09:00 UTC window) runs too late: the eve run for tomorrow
        # must be recorded before the T-1 18:00 local decision. Retry missing runs during
        # the configured local hour (forecast_retry_hour_local; 17 = hour before T-1 18:00,
        # when the 12Z UTC run is already published).
        if cfg.forecast_models:
            counters["eve_forecasts"] = {}
            for series in cfg.series:
                st = series.station
                local = now.astimezone(ZoneInfo(st.timezone))
                if local.hour != cfg.forecast_retry_hour_local:
                    continue
                target = local.date() + timedelta(days=1)
                for model in cfg.forecast_models:
                    key = f"{st.station_id}/{model}"
                    result = ingest_eve_forecasts(
                        registry, client, latitude=st.latitude, longitude=st.longitude,
                        timezone_name=st.timezone, start=target, end=target, model=model,
                    )
                    counters["eve_forecasts"][key] = result
                    if result.get("errors") or result.get("incomplete"):
                        errors.append(f"{key}: full forecast unavailable")
        if errors:
            counters["errors"] = len(errors)
            status = "partial"
    except Exception as exc:  # noqa: BLE001
        status = "failed"
        errors.append(f"{type(exc).__name__}: {exc}")
        registry.record_job_alert("prices", "failed_run", f"prices {slot}: {type(exc).__name__}: {exc}")

    registry.finish_job("prices", slot, status, counters, "; ".join(errors[:5]) or None)
    return {
        "status": status, "job": "prices", "run_key": slot, "counters": counters,
        "errors": errors[:20], "alerts": alerts,
    }


# --- job daily-cities -------------------------------------------------------
def _station_profile_obj(registry: Registry, station_id: str) -> ResolutionProfile | None:
    row = registry.conn.execute(
        "SELECT profile_json FROM resolution_profiles WHERE station_id=? "
        "ORDER BY version DESC LIMIT 1",
        (station_id,),
    ).fetchone()
    if row is None:
        return None
    return ResolutionProfile.model_validate_json(row["profile_json"])


def run_daily_shadow(
    registry: Registry,
    client: HttpClient,
    iem_client: HttpClient,
    cfg: ShadowConfig,
    *,
    day: date | None = None,
    now: datetime | None = None,
) -> dict:
    """Ежедневное обслуживание теневого режима по всем станциям конфига:
    контракты и итоги (последние 30 закрытых событий), наблюдения и суточные факты за вчера,
    выпуски ECMWF+GFS «накануне» на сегодня."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    run_key = (day or now.date()).isoformat()
    prev = registry.get_job_run("daily-cities", run_key)
    if prev and prev["status"] == "success":
        return {"status": "skipped", "job": "daily-cities", "run_key": run_key, "reason": "already success"}
    registry.start_job("daily-cities", run_key)
    counters: dict = {
        "stations": 0, "contracts": {}, "observations": {}, "daily_actuals": {},
        "forecast_eve": {},
    }
    errors: list[str] = []
    status = "success"
    try:
        for s in cfg.series:
            sid = s.station.station_id
            prof = _station_profile_obj(registry, sid)
            if prof is None:
                errors.append(f"{sid}: профиль не найден в реестре — пропуск")
                continue
            tz = ZoneInfo(s.station.timezone)
            today_local = day or now.astimezone(tz).date()
            yesterday_local = today_local - timedelta(days=1)
            try:
                counters["contracts"][sid] = ingest_contracts(
                    client, registry, station=s.station, profile=prof,
                    series_id=s.series_id, max_events=30,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"contracts {sid}: {type(exc).__name__}: {exc}")
            iem_code = s.station.external_ids.get("iem") or sid
            try:
                counters["observations"][sid] = ingest_observations(
                    registry, iem_client, station_code=iem_code, station_id=sid,
                    timezone_name=s.station.timezone, start=yesterday_local, end=yesterday_local,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"observations {sid}: {type(exc).__name__}: {exc}")
            try:
                counters["daily_actuals"][sid] = ingest_daily_actuals(
                    registry, iem_client, station_code=iem_code, station_id=sid,
                    timezone_name=s.station.timezone, start=yesterday_local, end=yesterday_local,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"daily_actuals {sid}: {type(exc).__name__}: {exc}")
            for model in ("ecmwf_ifs", "gfs_global"):
                try:
                    counters["forecast_eve"].setdefault(model, {})[sid] = ingest_eve_forecasts(
                        registry, client, latitude=s.station.latitude, longitude=s.station.longitude,
                        timezone_name=s.station.timezone, start=today_local, end=today_local,
                        model=model, run_hour=12,
                    )
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"forecast {model} {sid}: {type(exc).__name__}: {exc}")
            counters["stations"] += 1
        if errors:
            status = "partial"
    except Exception as exc:  # noqa: BLE001
        status = "failed"
        errors.append(f"{type(exc).__name__}: {exc}")
        registry.record_job_alert(
            "daily-cities", "failed_run", f"daily-cities {run_key}: {type(exc).__name__}: {exc}"
        )
    registry.finish_job("daily-cities", run_key, status, counters, "; ".join(errors[:5]) or None)
    return {
        "status": status, "job": "daily-cities", "run_key": run_key,
        "counters": counters, "errors": errors[:20],
    }
