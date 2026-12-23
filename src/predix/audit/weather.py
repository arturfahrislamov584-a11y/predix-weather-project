from __future__ import annotations

import csv
import io
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from .http import HttpClient

IEM_ASOS = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
NCEI = "https://www.ncei.noaa.gov/access/services/data/v1"
OPEN_METEO_SINGLE = "https://single-runs-api.open-meteo.com/v1/forecast"
OPEN_METEO_PREVIOUS = "https://previous-runs-api.open-meteo.com/v1/forecast"
OPEN_METEO_ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
OPEN_METEO_ENSEMBLE = "https://ensemble-api.open-meteo.com/v1/ensemble"
NWS = "https://api.weather.gov"
AVIATION_WEATHER = "https://aviationweather.gov/api/data/metar"
METEOSTAT_BULK = "https://bulk.meteostat.net/v2/hourly"


def parse_iem_asos(text: str) -> list[tuple[datetime, Decimal | None]]:
    """Разобрать CSV IEM ASOS: station,valid,tmpf (valid — локальное время зоны)."""
    reader = csv.DictReader(io.StringIO(text))
    rows: list[tuple[datetime, Decimal | None]] = []
    for row in reader:
        valid = (row.get("valid") or "").strip()
        if not valid:
            continue
        ts = datetime.strptime(valid, "%Y-%m-%d %H:%M")
        raw = (row.get("tmpf") or "").strip()
        value: Decimal | None
        if raw in ("", "M", "T"):
            value = None
        else:
            try:
                value = Decimal(raw)
            except InvalidOperation:
                value = None
        rows.append((ts, value))
    return rows


def fetch_iem_asos(
    client: HttpClient,
    station: str,
    day: date,
    tz: str = "America/New_York",
    *,
    report_type: int = 3,
) -> list[tuple[datetime, Decimal | None]]:
    # report_type=3 — часовые METAR, 4 — специальные сводки; вместе дают более
    # полный максимум, чем только часовые.
    params = {
        "station": station,
        "data": "tmpf",
        "year1": day.year,
        "month1": day.month,
        "day1": day.day,
        "year2": day.year,
        "month2": day.month,
        "day2": day.day,
        "tz": tz,
        "format": "onlycomma",
        "latlon": "no",
        "elev": "no",
        "missing": "M",
        "trace": "T",
        "direct": "no",
        "report_type": [report_type, 4] if report_type == 3 else [report_type],
    }
    resp = client.get(IEM_ASOS, params, category="weather/iem_asos")
    return parse_iem_asos(resp.text())


def fetch_iem_asos_range(
    client: HttpClient,
    station: str,
    start: date,
    end: date,
    tz: str = "America/New_York",
    *,
    report_type: int = 3,
) -> list[tuple[datetime, Decimal | None]]:
    """Один запрос IEM ASOS за диапазон локальных дат [start, end]."""
    params = {
        "station": station,
        "data": "tmpf",
        "year1": start.year, "month1": start.month, "day1": start.day,
        "year2": end.year, "month2": end.month, "day2": end.day,
        "tz": tz,
        "format": "onlycomma",
        "latlon": "no",
        "elev": "no",
        "missing": "M",
        "trace": "T",
        "direct": "no",
        "report_type": [report_type, 4] if report_type == 3 else [report_type],
    }
    resp = client.get(IEM_ASOS, params, category="weather/iem_asos")
    return parse_iem_asos(resp.text())


def iem_daily_max(client: HttpClient, station: str, day: date, tz: str) -> dict:
    try:
        rows = fetch_iem_asos(client, station, day, tz)
    except Exception as exc:  # noqa: BLE001 - аудит фиксирует сбой как отсутствие данных
        return {
            "date": day.isoformat(),
            "max_f": None,
            "max_time": None,
            "n_rows": 0,
            "n_values": 0,
            "n_missing": 0,
            "error": f"{type(exc).__name__}: {str(exc)[:160]}",
        }
    valued = [(ts, v) for ts, v in rows if v is not None]
    if not valued:
        return {
            "date": day.isoformat(),
            "max_f": None,
            "max_time": None,
            "n_rows": len(rows),
            "n_values": 0,
            "n_missing": len(rows),
            "error": None,
        }
    max_ts, max_val = max(valued, key=lambda x: x[1])
    return {
        "date": day.isoformat(),
        "max_f": float(max_val),
        "max_time": max_ts.strftime("%Y-%m-%d %H:%M"),
        "n_rows": len(rows),
        "n_values": len(valued),
        "n_missing": len(rows) - len(valued),
        "error": None,
    }


def fetch_ncei_daily(
    client: HttpClient,
    station: str,
    start: date,
    end: date,
) -> dict[str, dict]:
    params = {
        "dataset": "daily-summaries",
        "stations": station,
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "dataTypes": "TMAX,TMIN",
        "format": "json",
        "units": "standard",
    }
    data, _ = client.get_json(NCEI, params, category="weather/ncei")
    out: dict[str, dict] = {}
    if isinstance(data, list):
        for row in data:
            if isinstance(row, dict) and row.get("DATE"):
                out[str(row["DATE"])] = row
    return out


def _clean_number(value) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def ncei_tmax(rows: dict[str, dict], day: date) -> float | None:
    row = rows.get(day.isoformat())
    return _clean_number(row.get("TMAX")) if row else None


def fetch_open_meteo_single_run(
    client: HttpClient,
    latitude: float,
    longitude: float,
    *,
    run: str,
    forecast_days: int = 3,
    model: str = "ecmwf_ifs",
    timezone: str = "America/New_York",
    temperature_unit: str = "fahrenheit",
) -> dict:
    # Для Single Runs API start_date/end_date не работают (HTTP 400);
    # горизонт задаётся forecast_days от времени запуска run.
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "run": run,
        "models": model,
        "hourly": "temperature_2m",
        "forecast_days": forecast_days,
        "temperature_unit": temperature_unit,
        "timezone": timezone,
    }
    data, _ = client.get_json(OPEN_METEO_SINGLE, params, category="weather/open_meteo_single_runs")
    return data if isinstance(data, dict) else {}


def fetch_open_meteo_previous_runs(
    client: HttpClient, latitude: float, longitude: float, *, timezone: str = "America/New_York"
) -> dict:
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "hourly": "temperature_2m",
        "temperature_unit": "fahrenheit",
        "timezone": timezone,
        "past_days": 2,
        "forecast_days": 1,
    }
    data, _ = client.get_json(
        OPEN_METEO_PREVIOUS, params, category="weather/open_meteo_previous_runs"
    )
    return data if isinstance(data, dict) else {}


def fetch_open_meteo_archive(
    client: HttpClient, latitude: float, longitude: float, day: date, *, timezone: str = "America/New_York"
) -> dict:
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "start_date": day.isoformat(),
        "end_date": day.isoformat(),
        "hourly": "temperature_2m",
        "temperature_unit": "fahrenheit",
        "timezone": timezone,
    }
    data, _ = client.get_json(OPEN_METEO_ARCHIVE, params, category="weather/open_meteo_archive")
    return data if isinstance(data, dict) else {}


def fetch_nws_latest_observation(client: HttpClient, station: str = "KLGA") -> dict:
    data, _ = client.get_json(
        f"{NWS}/stations/{station}/observations/latest", category="weather/nws_latest"
    )
    return data if isinstance(data, dict) else {}


def fetch_nws_observations(
    client: HttpClient, station: str, start: datetime, end: datetime
) -> list[dict]:
    params = {
        "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    data, _ = client.get_json(
        f"{NWS}/stations/{station}/observations", params, category="weather/nws_observations"
    )
    if isinstance(data, dict):
        return data.get("features", [])
    return []


def fetch_metars(client: HttpClient, ids: str = "KLGA", hours: int = 2) -> list[dict]:
    data, _ = client.get_json(
        AVIATION_WEATHER, {"ids": ids, "format": "json", "hours": hours},
        category="weather/aviationweather",
    )
    return data if isinstance(data, list) else []
