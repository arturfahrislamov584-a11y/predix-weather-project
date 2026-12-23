from __future__ import annotations

import csv
import json
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .config import AuditConfig
from .http import HttpClient
from .polymarket import (
    CLOB,
    DATA_API,
    GAMMA,
    fetch_book,
    fetch_event_by_slug,
    fetch_price_history,
    fetch_series_events,
    fetch_trades,
    summarize_event,
)
from .timeutil import iso_utc, parse_utc
from .weather import (
    METEOSTAT_BULK,
    OPEN_METEO_ENSEMBLE,
    fetch_iem_asos,
    fetch_metars,
    fetch_ncei_daily,
    fetch_nws_latest_observation,
    fetch_nws_observations,
    fetch_open_meteo_archive,
    fetch_open_meteo_previous_runs,
    fetch_open_meteo_single_run,
)

WEATHER_COLUMNS = [
    "поставщик", "продукт", "endpoint", "станции_или_координаты", "переменные", "единицы",
    "шаг", "глубина_архива_выпусков", "фактическая_задержка", "достоверность_задержки",
    "квоты", "лицензия", "стоимость", "дата_проверки", "статус", "примечания",
]
MARKET_COLUMNS = [
    "поставщик", "продукт", "endpoint", "метаданные", "история_цен", "текущие_стаканы",
    "сделки", "комиссии", "идентификаторы_токенов", "rest_или_поток", "точность_времени",
    "пропуски", "ограничения_хранения", "автоматический_доступ", "дата_проверки", "статус",
    "примечания",
]


def _probe(fn) -> dict:
    t0 = time.perf_counter()
    try:
        res = fn()
        return {"ok": True, "latency_s": round(time.perf_counter() - t0, 3), "res": res, "error": ""}
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "latency_s": round(time.perf_counter() - t0, 3),
            "res": None,
            "error": f"{type(exc).__name__}: {str(exc)[:220]}",
        }


def _lat(p: dict) -> str:
    return f"HTTP {p['latency_s']:.3f} с (замер этого прогона)" if p["ok"] else f"ошибка: {p['error']}"


def _write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row.get(col, "") for col in columns})


def run_sources_audit(
    client: HttpClient, cfg: AuditConfig, out_dir: Path, data_dir: Path
) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    checked = iso_utc(now)
    checked_short = now.strftime("%Y-%m-%d %H:%M UTC")
    coords = f"{cfg.latitude},{cfg.longitude}"
    probe_day = date(2026, 2, 19)

    weather_rows: list[dict] = []
    probe_log: dict = {}

    # --- Open-Meteo: отдельный запуск ECMWF IFS ---
    run_dt = (now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    run_str = run_dt.strftime("%Y-%m-%dT%H:%M")
    p = _probe(
        lambda: fetch_open_meteo_single_run(
            client, cfg.latitude, cfg.longitude, run=run_str,
            forecast_days=3, timezone=cfg.timezone,
        )
    )
    temps = (p["res"] or {}).get("hourly", {}).get("temperature_2m", []) if p["ok"] else []
    ok = p["ok"] and any(t is not None for t in temps)
    probe_log["open_meteo_single_run"] = {"ok": ok, "latency_s": p["latency_s"], "error": p["error"], "n": len(temps), "run": run_str}
    weather_rows.append({
        "поставщик": "Open-Meteo", "продукт": "Single Runs API (ECMWF IFS 9 km, models=ecmwf_ifs)",
        "endpoint": "https://single-runs-api.open-meteo.com/v1/forecast",
        "станции_или_координаты": coords,
        "переменные": "temperature_2m (запрос hourly; доступны и другие переменные модели)",
        "единицы": "°F / °C (temperature_unit)",
        "шаг": "1 ч (hourly)",
        "глубина_архива_выпусков": "по документации: ECMWF IFS HRES 9 км — с 2024-03-14; остальные модели — с 2026-04-02; не более одного запуска за 3 ч",
        "фактическая_задержка": f"{_lat(p)}; выпуск run={run_str} в архиве найден" if ok else _lat(p),
        "достоверность_задержки": "задержка публикации модели не измерена: по документации 4–6 ч для глобальных моделей; фактическое время появления выпуска в архиве требует отдельного замера",
        "квоты": "документированные лимиты бесплатного тарифа в этом прогоне не исследованы",
        "лицензия": "условия Open-Meteo (проверить на дату использования; бесплатный доступ для некоммерческого использования)",
        "стоимость": "0 для некоммерческого использования; коммерческое — по тарифам Open-Meteo",
        "дата_проверки": checked_short,
        "статус": "доступен, живой запрос успешен" if ok else "недоступен/ошибка в этом прогоне",
        "примечания": f"точек temperature_2m={len(temps)}; run= обязательный параметр",
    })

    p = _probe(lambda: fetch_open_meteo_previous_runs(client, cfg.latitude, cfg.longitude, timezone=cfg.timezone))
    prev_temps = (p["res"] or {}).get("hourly", {}).get("temperature_2m", []) if p["ok"] else []
    probe_log["open_meteo_previous_runs"] = {"ok": p["ok"] and bool(prev_temps), "latency_s": p["latency_s"], "error": p["error"], "n": len(prev_temps)}
    weather_rows.append({
        "поставщик": "Open-Meteo", "продукт": "Previous Model Runs API",
        "endpoint": "https://previous-runs-api.open-meteo.com/v1/forecast",
        "станции_или_координаты": coords, "переменные": "temperature_2m и др.",
        "единицы": "°F / °C", "шаг": "1 ч", "глубина_архива_выпусков": "по документации — предыдущие прогоны моделей; глубина в этом прогоне не исследована",
        "фактическая_задержка": _lat(p),
        "достоверность_задержки": "не измерялась",
        "квоты": "не исследованы", "лицензия": "условия Open-Meteo", "стоимость": "0 (некоммерч.)",
        "дата_проверки": checked_short,
        "статус": "доступен" if (p["ok"] and prev_temps) else "ошибка/пусто",
        "примечания": f"точек={len(prev_temps)}; альтернатива для отдельных выпусков при отсутствии Single Runs",
    })

    p = _probe(lambda: fetch_open_meteo_archive(client, cfg.latitude, cfg.longitude, probe_day, timezone=cfg.timezone))
    arch_temps = (p["res"] or {}).get("hourly", {}).get("temperature_2m", []) if p["ok"] else []
    probe_log["open_meteo_archive"] = {"ok": p["ok"] and bool(arch_temps), "latency_s": p["latency_s"], "error": p["error"], "n": len(arch_temps)}
    weather_rows.append({
        "поставщик": "Open-Meteo", "продукт": "Historical Weather API (archive)",
        "endpoint": "https://archive-api.open-meteo.com/v1/archive",
        "станции_или_координаты": coords, "переменные": "temperature_2m и др.",
        "единицы": "°F / °C", "шаг": "1 ч", "глубина_архива_выпусков": "исторические данные (не отдельные выпуски прогноза); глубина не измерялась",
        "фактическая_задержка": _lat(p),
        "достоверность_задержки": "ретроспективный архив, для оперативного решения не использовался",
        "квоты": "не исследованы", "лицензия": "условия Open-Meteo", "стоимость": "0 (некоммерч.)",
        "дата_проверки": checked_short,
        "статус": "доступен" if (p["ok"] and arch_temps) else "ошибка/пусто",
        "примечания": f"проверка за {probe_day.isoformat()}: точек={len(arch_temps)}",
    })

    p = _probe(lambda: client.get_json(
        "https://api.open-meteo.com/v1/forecast",
        {"latitude": cfg.latitude, "longitude": cfg.longitude, "hourly": "temperature_2m",
         "temperature_unit": "fahrenheit", "timezone": cfg.timezone, "past_days": 1, "forecast_days": 1},
        category="weather/open_meteo_forecast",
    )[0])
    fc_temps = (p["res"] or {}).get("hourly", {}).get("temperature_2m", []) if p["ok"] else []
    probe_log["open_meteo_forecast"] = {"ok": p["ok"] and bool(fc_temps), "latency_s": p["latency_s"], "error": p["error"], "n": len(fc_temps)}
    weather_rows.append({
        "поставщик": "Open-Meteo", "продукт": "Weather Forecast API (best match)",
        "endpoint": "https://api.open-meteo.com/v1/forecast",
        "станции_или_координаты": coords, "переменные": "temperature_2m и др.",
        "единицы": "°F / °C", "шаг": "1 ч / 15 мин (часть переменных)",
        "глубина_архива_выпусков": "оперативный прогноз; в архиве не сохраняет отдельные выпуски",
        "фактическая_задержка": _lat(p),
        "достоверность_задержки": "для H1/H2 как единственный источник не годится: смешивает выпуски моделей",
        "квоты": "не исследованы", "лицензия": "условия Open-Meteo", "стоимость": "0 (некоммерч.)",
        "дата_проверки": checked_short,
        "статус": "доступен" if (p["ok"] and fc_temps) else "ошибка/пусто",
        "примечания": f"точек={len(fc_temps)}",
    })

    weather_rows.append({
        "поставщик": "Open-Meteo", "продукт": "Ensemble API",
        "endpoint": OPEN_METEO_ENSEMBLE, "станции_или_координаты": coords,
        "переменные": "ансамбль temperature_2m по членам", "единицы": "°F / °C", "шаг": "1 ч / 3 ч (зависит от модели)",
        "глубина_архива_выпусков": "не исследовалась",
        "фактическая_задержка": "не проверялся живой запрос в этом прогоне",
        "достоверность_задержки": "—", "квоты": "не исследованы", "лицензия": "условия Open-Meteo",
        "стоимость": "0 (некоммерч.)", "дата_проверки": checked_short,
        "статус": "не проверено",
        "примечания": "нужен для равновесного ансамбля H1; проверить модели и глубину архива",
    })

    # --- NWS API ---
    p = _probe(lambda: fetch_nws_latest_observation(client, cfg.station_id))
    props = (p["res"] or {}).get("properties", {}) if p["ok"] else {}
    nws_temp = (props.get("temperature") or {}).get("value")
    probe_log["nws_latest"] = {"ok": p["ok"] and nws_temp is not None, "latency_s": p["latency_s"], "error": p["error"]}
    weather_rows.append({
        "поставщик": "NWS / NOAA", "продукт": "API weather.gov: наблюдения станции (последние)",
        "endpoint": f"https://api.weather.gov/stations/{cfg.station_id}/observations/latest",
        "станции_или_координаты": cfg.station_id, "переменные": "temperature, dewpoint, wind, pressure, humidity и др.",
        "единицы": "°C в JSON (unitCode wmoUnit:degC), скорость km/h", "шаг": "5 мин / специальные сводки (ASOS)",
        "глубина_архива_выпусков": "оперативные наблюдения; исторический список ограничен по глубине хранения",
        "фактическая_задержка": f"{_lat(p)}; timestamp={props.get('timestamp', '—')}",
        "достоверность_задержки": "задержка публикации относительно observed_at не измерялась",
        "квоты": "требуется User-Agent; документированные лимиты не исследованы",
        "лицензия": "данные NWS (open data, проверить условия использования API)", "стоимость": "0",
        "дата_проверки": checked_short,
        "статус": "доступен" if (p["ok"] and nws_temp is not None) else "ошибка",
        "примечания": f"temperature={nws_temp} °C; для внутридневных H2 наблюдений подходит как живой источник",
    })

    hist_start = now - timedelta(days=40)
    p = _probe(lambda: fetch_nws_observations(client, cfg.station_id, hist_start, hist_start + timedelta(days=1)))
    n_hist = len(p["res"]) if p["ok"] and isinstance(p["res"], list) else 0
    probe_log["nws_history_40d"] = {"ok": p["ok"], "latency_s": p["latency_s"], "error": p["error"], "n": n_hist}
    weather_rows.append({
        "поставщик": "NWS / NOAA", "продукт": "API weather.gov: исторический список наблюдений",
        "endpoint": f"https://api.weather.gov/stations/{cfg.station_id}/observations",
        "станции_или_координаты": cfg.station_id, "переменные": "temperature и др.",
        "единицы": "°C", "шаг": "5 мин / METAR",
        "глубина_архива_выпусков": "ограничена: запрос за дату 40-дневной давности вернул записей: " + str(n_hist),
        "фактическая_задержка": _lat(p),
        "достоверность_задержки": "—", "квоты": "требуется User-Agent",
        "лицензия": "данные NWS", "стоимость": "0", "дата_проверки": checked_short,
        "статус": "годится для свежего сбора; история недоступна" if n_hist == 0 else "история доступна",
        "примечания": "для ретроспективного H2 использовать IEM ASOS / NCEI",
    })

    # --- IEM ASOS ---
    p = _probe(lambda: fetch_iem_asos(client, cfg.iem_station, probe_day, cfg.timezone))
    rows_iem = p["res"] if p["ok"] else []
    n_val = sum(1 for _, v in rows_iem if v is not None) if rows_iem else 0
    probe_log["iem_asos"] = {"ok": p["ok"] and n_val > 0, "latency_s": p["latency_s"], "error": p["error"], "n_rows": len(rows_iem), "n_values": n_val}
    weather_rows.append({
        "поставщик": "Iowa Environmental Mesonet (IEM)", "продукт": "ASOS/METAR archive: request/asos.py",
        "endpoint": "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py",
        "станции_или_координаты": f"{cfg.iem_station} (LaGuardia)", "переменные": "tmpf (температура °F; доступны и др.)",
        "единицы": "°F (tmpf)", "шаг": "часовые METAR + специальные сводки (report_type 3,4); 5-мин (report_type=1, много пропусков)",
        "глубина_архива_выпусков": "архив METAR за годы (глубина в этом прогоне не измерялась)",
        "фактическая_задержка": f"{_lat(p)}; проверка за {probe_day.isoformat()}",
        "достоверность_задержки": "задержка появления сводки в архиве не измерялась; для H3 проверять отдельно",
        "квоты": "наблюдались HTTP 429 при частых запросах → выдерживать интервал ~1–2 с между запросами",
        "лицензия": "производные данных NWS; условия IEM уточнить", "стоимость": "0",
        "дата_проверки": checked_short,
        "статус": "доступен" if (p["ok"] and n_val > 0) else "ошибка/пусто",
        "примечания": f"строк={len(rows_iem)}, значений={n_val}; используется для сверки итогов (settlement_audit)",
    })

    # --- NCEI ---
    p = _probe(lambda: fetch_ncei_daily(client, cfg.ncei_station, date(2026, 2, 18), date(2026, 2, 20)))
    probe_log["ncei_daily"] = {"ok": p["ok"] and bool(p["res"]), "latency_s": p["latency_s"], "error": p["error"], "n": len(p["res"] or {})}
    weather_rows.append({
        "поставщик": "NOAA NCEI", "продукт": "Daily Summaries (GHCND, access/services)",
        "endpoint": "https://www.ncei.noaa.gov/access/services/data/v1",
        "станции_или_координаты": f"{cfg.ncei_station} (KLGA)", "переменные": "TMAX, TMIN (и др.)",
        "единицы": "°F при units=standard (по умолчанию десятые °C — проверено)",
        "шаг": "сутки (климатические сутки, местное стандартное время)",
        "глубина_архива_выпусков": "многолетний архив суточных сводок; глубина не измерялась",
        "фактическая_задержка": _lat(p),
        "достоверность_задержки": "ретроспектива; задержка публикации не измерялась",
        "квоты": "не исследованы", "лицензия": "данные NOAA (проверить условия)",
        "стоимость": "0", "дата_проверки": checked_short,
        "статус": "доступен" if (p["ok"] and p["res"]) else "ошибка/пусто",
        "примечания": "сутки NCEI могут отличаться от локальных календарных суток Wunderground — только вспомогательная сверка",
    })

    # --- Aviation Weather ---
    p = _probe(lambda: fetch_metars(client, cfg.station_id, hours=2))
    probe_log["aviationweather_metar"] = {"ok": p["ok"] and bool(p["res"]), "latency_s": p["latency_s"], "error": p["error"], "n": len(p["res"] or [])}
    weather_rows.append({
        "поставщик": "NOAA Aviation Weather Center", "продукт": "METAR API",
        "endpoint": "https://aviationweather.gov/api/data/metar",
        "станции_или_координаты": cfg.station_id, "переменные": "temp, dewp, wdir, wspd, altim, rawOb",
        "единицы": "°C в JSON (temp), rawOb в METAR (°C)", "шаг": "METAR/SPECI (обычно ~ежеминутно/5–60 мин)",
        "глубина_архива_выпусков": "только свежие наблюдения (параметр hours); архивной глубины нет",
        "фактическая_задержка": _lat(p),
        "достоверность_задержки": "receiptTime/obsTime в ответе; задержка не измерялась",
        "квоты": "не исследованы", "лицензия": "данные NOAA", "стоимость": "0",
        "дата_проверки": checked_short,
        "статус": "доступен" if (p["ok"] and p["res"]) else "ошибка/пусто",
        "примечания": f"записей за 2 ч={len(p['res'] or [])}; удобно для оперативного внутридневного H2",
    })

    # --- Wunderground (источник расчёта правил) ---
    wu_url = "https://www.wunderground.com/history/daily/us/ny/new-york-city/KLGA/date/2026-2-19"
    p = _probe(lambda: client.get(wu_url, category="weather/wunderground", allow_status=(403,)))
    wu_status = p["res"].status if p["ok"] else None
    wu_body = p["res"].text()[:160].replace("\n", " ") if p["ok"] else ""
    probe_log["wunderground"] = {"ok": wu_status == 200, "http_status": wu_status, "latency_s": p["latency_s"], "error": p["error"]}
    weather_rows.append({
        "поставщик": "The Weather Company (Weather Underground)", "продукт": "History: KLGA daily",
        "endpoint": wu_url, "станции_или_координаты": "KLGA",
        "переменные": "суточный максимум температуры (источник правил события)", "единицы": "°F (отображение)",
        "шаг": "сутки (страница истории; данные ASOS)", "глубина_архива_выпусков": "страница за дату; программный доступ не подтверждён",
        "фактическая_задержка": f"HTTP {wu_status}; {wu_body}" if wu_status else _lat(p),
        "достоверность_задержки": "—", "квоты": "не определены",
        "лицензия": "проприетарные данные Weather Underground", "стоимость": "—",
        "дата_проверки": checked_short,
        "статус": "недоступен из РФ (HTTP 403)" if wu_status == 403 else (f"HTTP {wu_status}" if wu_status else "ошибка"),
        "примечания": "это официальный источник правил; автоматический сбор запрещён/недоступен в этой сети — ручная проверка",
    })

    # --- Meteostat ---
    p = _probe(lambda: client.get(f"{METEOSTAT_BULK}/72503.csv.gz", category="weather/meteostat"))
    mstone = len(p["res"].body) if p["ok"] else 0
    probe_log["meteostat_bulk"] = {"ok": p["ok"], "latency_s": p["latency_s"], "error": p["error"], "bytes": mstone}
    weather_rows.append({
        "поставщик": "Meteostat", "продукт": "Bulk hourly (станция 72503)",
        "endpoint": f"{METEOSTAT_BULK}/72503.csv.gz", "станции_или_координаты": "72503 (LGA)",
        "переменные": "temp и др. (hourly)", "единицы": "°C (по формату bulk, проверить)", "шаг": "1 ч",
        "глубина_архива_выпусков": "многолетний архив; глубина не измерялась",
        "фактическая_задержка": f"{_lat(p)}; скачано {mstone} байт" if p["ok"] else _lat(p),
        "достоверность_задержки": "—", "квоты": "не исследованы",
        "лицензия": "проверить лицензию Meteostat", "стоимость": "0",
        "дата_проверки": checked_short,
        "статус": "доступен" if p["ok"] and mstone > 0 else "ошибка",
        "примечания": "альтернативный источник истории наблюдений (если IEM/NCEI дадут пробелы)",
    })

    _write_csv(out_dir / "weather_sources.csv", WEATHER_COLUMNS, weather_rows)

    # ===================== Рыночные источники =====================
    market_rows: list[dict] = []

    p = _probe(lambda: fetch_series_events(client, cfg.series_id, closed=True, max_events=5))
    n_ev = len(p["res"]) if p["ok"] else 0
    probe_log["gamma_events"] = {"ok": p["ok"] and n_ev > 0, "latency_s": p["latency_s"], "error": p["error"], "n": n_ev}
    market_rows.append({
        "поставщик": "Polymarket", "продукт": "Gamma API: события/рынки серии",
        "endpoint": f"{GAMMA}/events?series_id={cfg.series_id}&limit=…&offset=…",
        "метаданные": "да (slug, title, description=правила, startDate, endDate, closedTime, markets, groupItemTitle, outcomePrices, volume, liquidity)",
        "история_цен": "нет (только последние bestBid/bestAsk/spread/volume)", "текущие_стаканы": "нет (только сводные поля)",
        "сделки": "нет", "комиссии": "да (feesEnabled, feeSchedule)", "идентификаторы_токенов": "да (clobTokenIds, conditionId)",
        "rest_или_поток": "REST GET", "точность_времени": "ISO 8601 UTC, без субсекундной точности получения",
        "пропуски": "возможны пустые/None поля bestBid/bestAsk", "ограничения_хранения": "история событий хранится; лимиты пагинации",
        "автоматический_доступ": "да, без ключа",
        "дата_проверки": checked_short,
        "статус": "доступен" if p["ok"] and n_ev > 0 else "ошибка",
        "примечания": f"эмпирически: limit=50 работает, limit≥100 → HTTP 406; пагинация offset; проверено событий={n_ev}",
    })

    # Активное событие для проб стаканов/истории/сделок
    token = None
    condition = None
    active_slug = None
    active_row = None
    try:
        raw_open = fetch_series_events(client, cfg.series_id, closed=False, max_events=5)
        open_events = [summarize_event(e) for e in raw_open]
        trading = [e for e in open_events if (parse_utc(e.get("end_date")) or now) > now]
        chosen = (trading or open_events or [None])[0]
        if chosen and chosen["markets"]:
            active_slug = chosen["slug"]
            mid = chosen["markets"][len(chosen["markets"]) // 2]
            token = mid.get("token_yes")
            condition = mid.get("condition_id")
            active_row = mid
    except Exception as exc:  # noqa: BLE001
        probe_log["active_event_error"] = str(exc)[:200]

    p = _probe(lambda: fetch_event_by_slug(client, active_slug)) if active_slug else {"ok": False, "latency_s": 0, "error": "нет активного события", "res": None}
    probe_log["gamma_event_by_slug"] = {"ok": bool(p["ok"] and p["res"]), "latency_s": p["latency_s"], "error": p["error"]}
    market_rows.append({
        "поставщик": "Polymarket", "продукт": "Gamma API: событие по slug",
        "endpoint": f"{GAMMA}/events?slug=<slug>", "метаданные": "да (полный объект события с рынками и описанием)",
        "история_цен": "нет", "текущие_стаканы": "нет", "сделки": "нет", "комиссии": "да",
        "идентификаторы_токенов": "да", "rest_или_поток": "REST GET",
        "точность_времени": "ISO 8601 UTC", "пропуски": "—", "ограничения_хранения": "—",
        "автоматический_доступ": "да", "дата_проверки": checked_short,
        "статус": "доступен" if p["ok"] and p["res"] else "ошибка/нет события",
        "примечания": f"проверено на {active_slug or '—'}: {_lat(p)}",
    })

    p = _probe(lambda: fetch_book(client, token)) if token else {"ok": False, "latency_s": 0, "error": "нет токена", "res": None}
    book = p["res"] if p["ok"] else None
    probe_log["clob_book"] = {"ok": bool(p["ok"] and book is not None), "latency_s": p["latency_s"], "error": p["error"]}
    book_detail = (
        f"bid={book['best_bid']} ask={book['best_ask']} уровней bid/ask={len(book['bids'])}/{len(book['asks'])}"
        if book else ""
    )
    market_rows.append({
        "поставщик": "Polymarket", "продукт": "CLOB API: текущий стакан",
        "endpoint": f"{CLOB}/book?token_id=<token>",
        "метаданные": "timestamp, hash, min_order_size, tick_size, neg_risk, last_trade_price",
        "история_цен": "нет (только текущее состояние)", "текущие_стаканы": "да (bids/asks с ценой и количеством)",
        "сделки": "нет", "комиссии": "—", "идентификаторы_токенов": "asset_id, market(condition)",
        "rest_или_поток": "REST GET (есть пакетный POST /books до 500 токенов)",
        "точность_времени": "timestamp в мс (по документации)", "пропуски": "пустые стороны допустимы",
        "ограничения_хранения": "истории стаканов нет — только текущий снимок; своя запись обязательна для H3",
        "автоматический_доступ": "да, без ключа", "дата_проверки": checked_short,
        "статус": "доступен" if book else "ошибка",
        "примечания": book_detail or p["error"],
    })

    for label, url, params in (
        ("CLOB API: лучшая цена (price)", f"{CLOB}/price", {"token_id": token, "side": "BUY"}),
        ("CLOB API: спред (spread)", f"{CLOB}/spread", {"token_id": token}),
        ("CLOB API: середина (midpoint)", f"{CLOB}/midpoint", {"token_id": token}),
    ):
        p = _probe(lambda u=url, pr=params: client.get_json(u, pr, category="polymarket/clob_quotes")[0]) if token else {"ok": False, "latency_s": 0, "error": "нет токена", "res": None}
        probe_log[label] = {"ok": p["ok"], "latency_s": p["latency_s"], "error": p["error"], "res": p["res"]}
        market_rows.append({
            "поставщик": "Polymarket", "продукт": label, "endpoint": url,
            "метаданные": "—", "история_цен": "нет", "текущие_стаканы": "сводный показатель по текущему стакану",
            "сделки": "нет", "комиссии": "—", "идентификаторы_токенов": "token_id",
            "rest_или_поток": "REST GET", "точность_времени": "текущий момент", "пропуски": "—",
            "ограничения_хранения": "—", "автоматический_доступ": "да", "дата_проверки": checked_short,
            "статус": "доступен" if p["ok"] else "ошибка",
            "примечания": f"ответ: {json.dumps(p['res'], ensure_ascii=False)[:120]}" if p["ok"] else p["error"],
        })

    p = _probe(lambda: fetch_price_history(client, token, interval="1d", bucket_seconds=3600)) if token else {"ok": False, "latency_s": 0, "error": "нет токена", "res": None}
    ph_n = len((p["res"] or {}).get("data", [])) if p["ok"] else 0
    probe_log["data_api_prices_history"] = {"ok": p["ok"], "latency_s": p["latency_s"], "error": p["error"], "n": ph_n}
    market_rows.append({
        "поставщик": "Polymarket", "продукт": "Data API v2: история цен (prices-history)",
        "endpoint": f"{DATA_API}/v2/prices-history?token_id=<token>",
        "метаданные": "data[]: timestamp, price, resolution_seconds; pagination",
        "история_цен": "да: interval/as_of или start/end (не более 15 суток на запрос) + bucket_seconds (60–86400)",
        "текущие_стаканы": "нет", "сделки": "нет",
        "комиссии": "—", "идентификаторы_токенов": "token_id",
        "rest_или_поток": "REST GET", "точность_времени": "timestamp epoch (сек), resolution_seconds (0 = точный тик)",
        "пропуски": "возможны разреженные страницы при недоступном разрешении",
        "ограничения_хранения": "1m ≥7 дней; 5m ≥60 дней; 30m ≥90 дней; 3h и 12h — постоянно (по документации)",
        "автоматический_доступ": "да", "дата_проверки": checked_short,
        "статус": "доступен" if p["ok"] else "ошибка",
        "примечания": f"активный токен, 1d/3600: точек={ph_n}; старый CLOB /prices-history и data-api v1 → HTTP 410 (миграция на /v2/*)",
    })

    p = _probe(lambda: fetch_trades(client, condition, limit=5)) if condition else {"ok": False, "latency_s": 0, "error": "нет condition", "res": None}
    tr_n = len(p["res"] or []) if p["ok"] else 0
    probe_log["data_api_trades"] = {"ok": p["ok"], "latency_s": p["latency_s"], "error": p["error"], "n": tr_n}
    market_rows.append({
        "поставщик": "Polymarket", "продукт": "Data API v2: сделки (trades)",
        "endpoint": f"{DATA_API}/v2/trades?condition=<conditionId>",
        "метаданные": "—",
        "история_цен": "нет (это поток сделок)", "текущие_стаканы": "нет",
        "сделки": "да: side, size, price, timestamp, token_id, condition_id, proxy_wallet, title, slug",
        "комиссии": "—", "идентификаторы_токенов": "token_id, condition_id",
        "rest_или_поток": "REST GET (есть cursor/пагинация — проверить параметры)", "точность_времени": "timestamp epoch (сек)",
        "пропуски": "—", "ограничения_хранения": "глубина истории сделок не измерялась",
        "автоматический_доступ": "да", "дата_проверки": checked_short,
        "статус": "доступен" if p["ok"] else "ошибка",
        "примечания": f"параметр condition (не market); сделок получено={tr_n}",
    })

    fee = active_row or {}
    market_rows.append({
        "поставщик": "Polymarket", "продукт": "Комиссии погодных рынков (поля Gamma)",
        "endpoint": f"{GAMMA}/events (поля feesEnabled, feeSchedule)",
        "метаданные": "feeSchedule: exponent, rate, takerOnly, rebateRate",
        "история_цен": "—", "текущие_стаканы": "—", "сделки": "—",
        "комиссии": f"feesEnabled={fee.get('fees_enabled')}, rate={fee.get('fee_rate')}, takerOnly={fee.get('fee_taker_only')}, rebateRate={fee.get('fee_rebate_rate')}",
        "идентификаторы_токенов": "—", "rest_или_поток": "REST GET", "точность_времени": "—",
        "пропуски": "—", "ограничения_хранения": "—", "автоматический_доступ": "да",
        "дата_проверки": checked_short, "статус": "получено",
        "примечания": "на 2026-12-23 погодные рынки имеют feesEnabled=true (тариф тейкера); формулу комиссии подтвердить в документации/эмпирически",
    })

    market_rows.append({
        "поставщик": "Polymarket", "продукт": "CLOB WebSocket (market/user channels)",
        "endpoint": "wss://ws-subscriptions-clob.polymarket.com/ws/market (по документации)",
        "метаданные": "—", "история_цен": "нет", "текущие_стаканы": "да, поток обновлений стакана",
        "сделки": "да, поток сделок", "комиссии": "—", "идентификаторы_токенов": "token_id",
        "rest_или_поток": "WebSocket", "точность_времени": "по документации — проверить поля времени",
        "пропуски": "требует обработки разрывов и контрольных снимков", "ограничения_хранения": "—",
        "автоматический_доступ": "не проверялся в этом прогоне", "дата_проверки": checked_short,
        "статус": "не проверено",
        "примечания": "нужен для H3 (реакция на новости); проверить лимиты соединений и схему сообщений",
    })

    _write_csv(out_dir / "market_sources.csv", MARKET_COLUMNS, market_rows)
    (data_dir / "sources.json").write_text(
        json.dumps({"checked_at": checked, "probes": probe_log}, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return [out_dir / "weather_sources.csv", out_dir / "market_sources.csv"]
