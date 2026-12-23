from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from ..audit.http import HttpClient
from ..audit.weather import fetch_iem_asos_range
from ..storage.registry import Registry


def ingest_observations(
    registry: Registry,
    client: HttpClient,
    *,
    station_code: str,
    station_id: str,
    timezone_name: str,
    start: date,
    end: date,
    variable: str = "temperature_2m",
    unit: str = "F",
) -> dict:
    """Загрузить почасовые METAR/SPECI IEM ASOS (tmpf) за локальные даты [start, end].

    Один запрос на весь диапазон; запись в одной транзакции. Исправленные значения
    получают новую ревизию, first_seen_at прежней ревизии не меняется.
    """
    tz = ZoneInfo(timezone_name)
    calls_before = len(client.responses)
    counts = {"days": (end - start).days + 1, "new": 0, "unchanged": 0, "revised": 0,
              "missing": 0, "errors": 0}

    try:
        rows = fetch_iem_asos_range(client, station_code, start, end, timezone_name)
    except Exception:  # noqa: BLE001 - сбой источника фиксируем в счётчике
        counts["errors"] += 1
        return counts

    raw_sha = client.responses[-1].sha256 if len(client.responses) > calls_before else None
    payload = []
    for naive_ts, value in rows:
        if value is None:
            counts["missing"] += 1
            continue
        observed_at = (
            naive_ts.replace(tzinfo=tz).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        payload.append(
            {
                "station_id": station_id,
                "source": "iem_asos",
                "observed_at": observed_at,
                "variable": variable,
                "value": str(value),
                "unit": unit,
                "raw_sha256": raw_sha,
            }
        )

    result = registry.bulk_upsert_observations(payload)
    counts.update(result)

    for resp in client.responses[calls_before:]:
        registry.register_raw(resp, source="iem", product="asos_tmpf")
    del client.responses[:]
    return counts


def compute_daily_maxima(
    rows: list[tuple[datetime, object]], timezone_name: str
) -> dict[str, dict]:
    """Суточные максимумы по локальным датам из ряда (локальное время, значение °F)."""
    out: dict[str, dict] = {}
    for ts, value in rows:
        if value is None:
            continue
        key = ts.date().isoformat()
        cur = out.get(key)
        val = float(value)
        if cur is None:
            out[key] = {"tmax_f": val, "max_time_local": ts.strftime("%Y-%m-%d %H:%M"), "n_values": 1}
        else:
            cur["n_values"] += 1
            if val > cur["tmax_f"]:
                cur["tmax_f"] = val
                cur["max_time_local"] = ts.strftime("%Y-%m-%d %H:%M")
    _ = timezone_name
    return out


def ingest_daily_actuals(
    registry: Registry,
    client: HttpClient,
    *,
    station_code: str,
    station_id: str,
    timezone_name: str,
    start: date,
    end: date,
) -> dict:
    """Рассчитать и сохранить суточные максимумы °F по IEM ASOS за [start, end]."""
    calls_before = len(client.responses)
    rows = fetch_iem_asos_range(client, station_code, start, end, timezone_name)
    raw_sha = client.responses[-1].sha256 if len(client.responses) > calls_before else None
    maxima = compute_daily_maxima(rows, timezone_name)
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = [
        (station_id, day_str, str(item["tmax_f"]), item["n_values"], item["max_time_local"],
         "iem_asos", now, raw_sha)
        for day_str, item in sorted(maxima.items())
    ]
    cur = registry.conn.executemany(
        """
        INSERT INTO daily_actuals(station_id, date, tmax_f, n_values, max_time_local, source,
            first_seen_at, raw_sha256)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(station_id, date) DO NOTHING
        """,
        payload,
    )
    registry.conn.commit()
    counts = {"days": len(maxima), "new": cur.rowcount, "unchanged": len(maxima) - cur.rowcount}
    for resp in client.responses[calls_before:]:
        registry.register_raw(resp, source="iem", product="asos_daily_actuals")
    del client.responses[:]
    return counts
