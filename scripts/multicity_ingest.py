"""Подготовка мультигородских данных: контракты, суточные факты, выпуски ECMWF+GFS, цены.

Запуск из корня проекта:  .venv\\Scripts\\python.exe scripts\\multicity_ingest.py [slug ...]
Без аргументов — все города из CITIES.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from predix.audit.http import HttpClient  # noqa: E402
from predix.audit.timeutil import iso_utc  # noqa: E402
from predix.domain.models import Outcome, ResolutionProfile  # noqa: E402
from predix.ingestion.contracts import ingest_contracts  # noqa: E402
from predix.ingestion.markets import ingest_prices_for_closed  # noqa: E402
from predix.ingestion.observations import ingest_daily_actuals  # noqa: E402
from predix.rules.loader import load_station  # noqa: E402
from predix.models.mvp import archive_run, forecast_daily_max
from predix.storage.registry import Registry  # noqa: E402

CITIES = [
    ("kaus", 11367), ("kdal", 10727), ("kord", 10726), ("kmia", 10728),
    ("ksea", 10734), ("kden", 10730), ("katl", 10739), ("khou", 11369),
]
FORECAST_START = date(2026, 8, 20)
FORECAST_END = date(2026, 12, 21)
ACTUAL_START = date(2016, 1, 1)
ACTUAL_END = date(2026, 12, 21)
MODELS = ("ecmwf_ifs", "gfs_global")
MAX_EVENTS = 140
PRICE_EVENTS = 8
WORKERS = 5


def placeholder_profile(station) -> ResolutionProfile:
    split = Decimal(50)
    outcomes = [
        Outcome(outcome_id="le_split", label="≤50", lower=None, upper=split,
                lower_inclusive=False, upper_inclusive=True, unit="F", sort_order=1),
        Outcome(outcome_id="gt_split", label=">50", lower=split, upper=None,
                lower_inclusive=False, upper_inclusive=False, unit="F", sort_order=2),
    ]
    return ResolutionProfile(
        profile_id=f"{station.station_id}_daily_max_f", version=1, station_id=station.station_id,
        product="auto template daily max (не проверялось)", unit="F", precision=0, outcomes=outcomes,
    )


def fetch_forecast(lat, lon, run_str, tz_name, model, forecast_days=2):
    params = {
        "latitude": lat, "longitude": lon, "run": run_str, "models": model,
        "hourly": "temperature_2m", "forecast_days": forecast_days,
        "temperature_unit": "fahrenheit", "timezone": tz_name,
    }
    url = "https://single-runs-api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "PredixWeatherAudit/0.1 (research)"})
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return url, resp.read(), None
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(1.2 * (attempt + 1))
    return url, None, str(last)


def ingest_city_forecasts(registry, raw_client, station, start, end, models, workers=WORKERS):
    tz = ZoneInfo(station.timezone)
    point = f"{station.latitude},{station.longitude}"
    product = "hourly temperature_2m"
    tasks = []
    day = start
    while day <= end:
        run_dt = archive_run(day, station.timezone, 12)
        run_iso = iso_utc(run_dt)
        run_str = run_dt.strftime("%Y-%m-%dT%H:%M")
        for model in models:
            if not registry.has_forecast_run(
                source="open_meteo_single_runs", model=model, run_time=run_iso,
                product=product, location_key=point,
            ) or forecast_daily_max(registry, model=model, run_time=run_iso, day=day,
                                    tz_name=station.timezone, point=point) is None:
                tasks.append((day, model, run_str, run_iso, run_dt))
        day += timedelta(days=1)
    counts = {"tasks": len(tasks), "ok": 0, "errors": 0, "values_new": 0}

    def work(task):
        day_, model_, run_str_, _, run_dt_ = task
        url, body, err = fetch_forecast(
            station.latitude, station.longitude, run_str_, station.timezone, model_,
            forecast_days=(day_ - run_dt_.date()).days + 1,
        )
        return task, url, body, err

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for task, url, body, err in ex.map(work, tasks):
            if body is None:
                counts["errors"] += 1
                continue
            data = json.loads(body.decode("utf-8"))
            resp = raw_client._store(
                url, 200, datetime.now(timezone.utc), "application/json", body,
                "weather/open_meteo_single_runs",
            )
            day_, model_, _, run_iso_, run_dt_ = task
            hourly = data.get("hourly") or {}
            times = hourly.get("time") or []
            vals = hourly.get("temperature_2m") or []
            values = []
            for t_str, val in zip(times, vals):
                if val is None:
                    continue
                local = datetime.strptime(t_str, "%Y-%m-%dT%H:%M")
                valid = local.replace(tzinfo=tz).astimezone(timezone.utc)
                values.append(
                    {
                        "valid_time": iso_utc(valid), "value": val,
                        "horizon_hours": round((valid - run_dt_).total_seconds() / 3600, 2),
                    }
                )
            registry.upsert_forecast_run(
                source="open_meteo_single_runs", model=model_, run_time=run_iso_,
                product=product, latitude=station.latitude, longitude=station.longitude,
                raw_sha256=resp.sha256, values_count=len(values), location_key=point,
            )
            counts["values_new"] += registry.insert_forecast_values(
                source="open_meteo_single_runs", model=model_, run_time=run_iso_, point=point,
                variable="temperature_2m", unit="F", values=values, raw_sha256=resp.sha256,
            )
            counts["ok"] += 1
    raw_client.drain_responses()
    return counts


def main() -> None:
    only = sys.argv[1:]
    registry = Registry(ROOT / "data" / "predix.db")
    raw_dir = ROOT / "data" / "raw"
    results = {}
    for slug, series_id in CITIES:
        if only and slug not in only:
            continue
        station = load_station(ROOT / "configs" / "stations" / f"{slug}.yaml")
        profile = placeholder_profile(station)
        out = {}
        client = HttpClient(raw_dir=raw_dir)
        out["contracts"] = ingest_contracts(
            client, registry, station=station, profile=profile, series_id=series_id,
            max_events=MAX_EVENTS,
        )
        iem = HttpClient(raw_dir=raw_dir, timeout=150.0, retries=4, backoff=3.0, min_interval=2.0)
        out["daily_actuals"] = ingest_daily_actuals(
            registry, iem, station_code=station.external_ids["iem"],
            station_id=station.station_id, timezone_name=station.timezone,
            start=ACTUAL_START, end=ACTUAL_END,
        )
        raw_client = HttpClient(raw_dir=raw_dir)
        out["forecasts"] = ingest_city_forecasts(
            registry, raw_client, station, FORECAST_START, FORECAST_END, MODELS
        )
        price_client = HttpClient(raw_dir=raw_dir)
        out["prices"] = ingest_prices_for_closed(
            price_client, registry, station_id=station.station_id, n_events=PRICE_EVENTS
        )
        results[slug] = out
        print(slug, json.dumps(out, ensure_ascii=False, default=str), flush=True)
    out_dir = ROOT / "data" / "audit"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "multicity_ingest.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    registry.close()


if __name__ == "__main__":
    main()
