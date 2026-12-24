from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from ..audit.http import HttpClient
from ..audit.timeutil import iso_utc
from ..audit.weather import fetch_open_meteo_single_run
from ..storage.registry import Registry
from ..models.mvp import archive_run, forecast_daily_max


def ingest_forecast_run(
    registry: Registry,
    client: HttpClient,
    *,
    latitude: float,
    longitude: float,
    run: str,
    timezone_name: str,
    model: str = "ecmwf_ifs",
    forecast_days: int = 3,
    variable: str = "temperature_2m",
    unit: str = "F",
    location_key: str | None = None,
) -> dict:
    """Загрузить один отдельный выпуск Open-Meteo Single Runs в реестр."""
    calls_before = len(client.responses)
    data = fetch_open_meteo_single_run(
        client, latitude, longitude, run=run, forecast_days=forecast_days,
        model=model, timezone=timezone_name,
    )
    run_dt = datetime.strptime(run, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
    run_iso = iso_utc(run_dt)
    raw_sha = client.responses[-1].sha256 if len(client.responses) > calls_before else None

    hourly = data.get("hourly") or {}
    times = hourly.get("time") or []
    values_raw = hourly.get(variable) or []
    tz = ZoneInfo(timezone_name)
    values = []
    for t_str, val in zip(times, values_raw):
        if val is None:
            continue
        local = datetime.strptime(t_str, "%Y-%m-%dT%H:%M")
        valid_utc = local.replace(tzinfo=tz).astimezone(timezone.utc)
        values.append(
            {
                "valid_time": iso_utc(valid_utc),
                "value": val,
                "horizon_hours": round((valid_utc - run_dt).total_seconds() / 3600, 2),
            }
        )

    point = location_key or f"{latitude},{longitude}"
    product = f"hourly {variable}"
    registry.upsert_forecast_run(
        source="open_meteo_single_runs", model=model, run_time=run_iso, product=product,
        latitude=latitude, longitude=longitude, raw_sha256=raw_sha, values_count=len(values),
        location_key=point,
    )
    new_values = registry.insert_forecast_values(
        source="open_meteo_single_runs", model=model, run_time=run_iso, point=point,
        variable=variable, unit=unit, values=values, raw_sha256=raw_sha,
    )

    for resp in client.responses[calls_before:]:
        registry.register_raw(resp, source="open_meteo", product="single_runs")
    # очищаем уже зарегистрированные ответы, чтобы не копить их в клиенте
    del client.responses[:]
    return {
        "run_time": run_iso,
        "model": model,
        "values_total": len(values),
        "values_new": new_values,
        "values_unchanged": len(values) - new_values,
    }


def ingest_eve_forecasts(
    registry: Registry,
    client: HttpClient,
    *,
    latitude: float,
    longitude: float,
    timezone_name: str,
    start,
    end,
    model: str = "ecmwf_ifs",
    run_hour: int = 12,
    forecast_days: int = 2,
    location_key: str | None = None,
) -> dict:
    """Загрузить выпуски «накануне» (последний run_hour UTC до местного полудня D-1) для локальных дат D в [start, end].

    Уже загруженные выпуски пропускаются без сетевого запроса.
    """
    from datetime import timedelta

    point = location_key or f"{latitude},{longitude}"
    counts = {"runs_requested": 0, "runs_skipped": 0, "runs_new": 0, "values_new": 0}
    product = "hourly temperature_2m"
    day = start
    while day <= end:
        run_dt = archive_run(day, timezone_name, run_hour)
        days = max(forecast_days, (day - run_dt.date()).days + 1)
        run_str = run_dt.strftime("%Y-%m-%dT%H:%M")
        run_iso = iso_utc(run_dt)
        if registry.has_forecast_run(
            source="open_meteo_single_runs", model=model, run_time=run_iso, product=product,
            location_key=point,
        ) and forecast_daily_max(registry, model=model, run_time=run_iso, day=day,
                                 tz_name=timezone_name, point=point) is not None:
            counts["runs_skipped"] += 1
            day += timedelta(days=1)
            continue
        counts["runs_requested"] += 1
        try:
            res = ingest_forecast_run(
                registry, client, latitude=latitude, longitude=longitude, run=run_str,
                timezone_name=timezone_name, model=model, forecast_days=days,
                location_key=point,
            )
            if forecast_daily_max(registry, model=model, run_time=run_iso, day=day,
                                  tz_name=timezone_name, point=point) is None:
                counts["incomplete"] = counts.get("incomplete", 0) + 1
            counts["runs_new"] += 1
            counts["values_new"] += res["values_new"]
        except Exception:  # noqa: BLE001 - сбой одного выпуска не валит пакет
            counts.setdefault("errors", 0)
            counts["errors"] += 1
        day += timedelta(days=1)
    return counts
