"""Демонстрационные синтетические данные для диагностики.

Заполняет временную базу (без записи в data/predix.db) событиями, запусками
заданий, снимками стаканов и прогнозами, чтобы показать:

- разрыв между успешными запусками 20 минут при лимите 15 (флаг);
- зависшее задание (RUNNING);
- событие с недостающим исходом;
- опоздавший выпуск прогноза (записан после момента решения).

Данные демонстрационные: не смешиваются с реальными наблюдениями.
"""
from __future__ import annotations

import sqlite3
import tempfile
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from ...domain.models import Station
from ...ingestion.shadow import ShadowConfig, ShadowSeries, parse_moment
from ...models.mvp import archive_run

DEMO_STATION = Station(
    station_id="KLGA",
    name="LaGuardia Airport, New York",
    latitude=40.7769,
    longitude=-73.874,
    elevation_m=6.0,
    timezone="America/New_York",
)

DEMO_START = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
DEMO_END = datetime(2026, 12, 23, 13, 30, tzinfo=timezone.utc)

_TZ = "America/New_York"


def demo_config() -> ShadowConfig:
    return ShadowConfig(
        series=[ShadowSeries(series_id=10005, station=DEMO_STATION)],
        bbo_levels=5,
        full_every_minutes=30,
        decision_moments_local=("T-1 12:00", "T-1 18:00", "T 08:00", "T 12:00"),
        prices_moments_local=("T-1 12:00", "T-1 18:00", "T 08:00", "T 12:00"),
        decision_window_minutes=15,
        trades_limit=200,
        prices_lookback_minutes=30,
        intraday_stale_minutes=15,
        prices_stale_minutes=45,
        forecast_models=("ecmwf_ifs", "gfs_global"),
    )


def demo_go_no_go() -> dict:
    return {
        "max_intraday_gap_minutes": 15,
        "min_share_events_with_actual": 0.95,
        "min_share_events_with_forecast": 0.95,
        "min_share_events_with_market_price": 0.80,
    }


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _demo_moments(event_end_local: datetime) -> list[datetime]:
    """UTC-моменты решения для даты события (локально), по минутам конфига."""
    tz = ZoneInfo(_TZ)
    event_day = event_end_local.date()
    out = []
    for spec in ("T-1 12:00", "T-1 18:00", "T 08:00", "T 12:00"):
        offset, hour, minute = parse_moment(spec)
        m = datetime.combine(event_day + timedelta(days=offset), dtime(hour, minute), tzinfo=tz)
        out.append(m.astimezone(timezone.utc))
    return out


def build_demo_db(tmp_dir: str | Path | None = None):
    """Создаёт временную SQLite-базу с демонстрационными данными.

    Возвращает (db_path, conn). Базу нужно закрывать/удалять через cleanup.
    """
    work = Path(tmp_dir) if tmp_dir else Path(tempfile.mkdtemp(prefix="predix_health_demo_"))
    work.mkdir(parents=True, exist_ok=True)
    db_path = work / "demo.db"
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    conn.executescript("""
    CREATE TABLE IF NOT EXISTS job_runs (
        job_name TEXT NOT NULL, run_key TEXT NOT NULL,
        started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL,
        counters_json TEXT, error TEXT,
        PRIMARY KEY (job_name, run_key)
    );
    CREATE TABLE IF NOT EXISTS events (
        event_id TEXT PRIMARY KEY, station_id TEXT, end_at TEXT,
        outcomes_count INTEGER
    );
    CREATE TABLE IF NOT EXISTS market_snapshots (
        snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT, outcome_id TEXT, token_id TEXT, side TEXT,
        fetched_at TEXT, source_ts TEXT, book_hash TEXT,
        best_bid TEXT, best_ask TEXT, bids_json TEXT, asks_json TEXT,
        snapshot_kind TEXT
    );
    CREATE TABLE IF NOT EXISTS forecast_runs (
        source TEXT, model TEXT, location_key TEXT, run_time TEXT,
        product TEXT, latitude REAL, longitude REAL,
        first_seen_at TEXT, ingested_at TEXT, raw_sha256 TEXT,
        values_count INTEGER, status TEXT,
        PRIMARY KEY (source, model, location_key, run_time, product)
    );
    CREATE TABLE IF NOT EXISTS job_alerts (
        alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        job_name TEXT NOT NULL,
        kind TEXT NOT NULL,
        message TEXT,
        details_json TEXT
    );
    """)

    start = DEMO_START

    # --- запуски intraday: успешные, затем разрыв 20 мин (порог 15), затем зависший
    runs = [
        (start, start + timedelta(minutes=5), "success", None),
        (start + timedelta(minutes=10), start + timedelta(minutes=14), "success", None),
        (start + timedelta(minutes=20), start + timedelta(minutes=24), "success", None),
        (start + timedelta(minutes=30), start + timedelta(minutes=34), "success", None),
        (start + timedelta(minutes=40), start + timedelta(minutes=44), "success", None),
        # разрыв 20 минут между завершениями (12:44 → 13:04) при пороге 15
        (start + timedelta(minutes=60), start + timedelta(minutes=64), "success", None),
        (start + timedelta(minutes=74), start + timedelta(minutes=78), "success", None),
        # зависшее задание: старт без завершения
        (start + timedelta(minutes=80), None, "RUNNING", "timeout: no completion after 30 min"),
        (start + timedelta(minutes=82), start + timedelta(minutes=86), "partial", "trades failed"),
        (start + timedelta(minutes=88), start + timedelta(minutes=92), "failed", "book fetch error"),
    ]
    for i, (s, f, status, err) in enumerate(runs):
        slot = s.strftime("%Y-%m-%dT%H:%MZ")
        conn.execute(
            "INSERT INTO job_runs(job_name, run_key, started_at, finished_at, status, error) VALUES (?, ?, ?, ?, ?, ?)",
            ("intraday", f"{slot}-{i}", _iso(s), _iso(f) if f else None, status, err),
        )

    # --- запуски prices: последовательно успешные (без разрывов)
    for i in range(0, 8):
        s = start + timedelta(minutes=15 * i)
        conn.execute(
            "INSERT INTO job_runs(job_name, run_key, started_at, finished_at, status) VALUES (?, ?, ?, ?, ?)",
            ("prices", s.strftime("%Y-%m-%dT%H:%MZ"), _iso(s), _iso(s + timedelta(minutes=1)), "success"),
        )

    # --- событие KLGA (день события = 2026-12-23), 2 ожидаемых исхода, 1 просмотрен
    event_id = "polymarket:demo-klga-1"
    event_end = datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc)
    conn.execute(
        "INSERT INTO events(event_id, station_id, end_at, outcomes_count) VALUES (?, ?, ?, ?)",
        (event_id, "KLGA", _iso(event_end), 2),
    )
    # снимки: только исход 101 посмотрели (12:25 и 12:40 UTC)
    conn.execute(
        "INSERT INTO market_snapshots(event_id, outcome_id, token_id, side, fetched_at, source_ts, book_hash, best_bid, best_ask, bids_json, asks_json, snapshot_kind) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (event_id, "101", "tok-1", "YES", _iso(start + timedelta(minutes=25)), "1", "h1", "0.4", "0.6", "[]", "[]", "full"),
    )
    conn.execute(
        "INSERT INTO market_snapshots(event_id, outcome_id, token_id, side, fetched_at, source_ts, book_hash, best_bid, best_ask, bids_json, asks_json, snapshot_kind) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (event_id, "101", "tok-1", "YES", _iso(start + timedelta(minutes=40)), "2", "h2", "0.5", "0.7", "[]", "[]", "bbo"),
    )

    # --- прогнозы: выпуск «накануне» (12Z UTC до местного полудня D-1):
    #     ecmwf_ifs записан до момента решения, gfs_global ПОЗДНО (после решения)
    event_day_local = event_end.astimezone(ZoneInfo(_TZ)).date()
    moments = _demo_moments(datetime.combine(event_day_local, dtime(0, 0), tzinfo=ZoneInfo(_TZ)))
    last_decision = max(m for m in moments if m <= event_end)
    eve_run = _iso(archive_run(event_day_local, _TZ, 12))
    for model, ingested in (
        ("ecmwf_ifs", last_decision - timedelta(minutes=10)),
        ("gfs_global", last_decision + timedelta(minutes=8)),
    ):
        conn.execute(
            "INSERT INTO forecast_runs(source, model, location_key, run_time, product, latitude, longitude, first_seen_at, ingested_at, raw_sha256, values_count, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("open_meteo_single_runs", model, "40.7769,-73.874", eve_run,
             "hourly temperature_2m", 40.7769, -73.874, _iso(ingested), _iso(ingested), "h", 24, "INGESTED"),
        )

    # --- алерт за период (до commit)
    conn.execute(
        "INSERT INTO job_alerts(created_at, job_name, kind, message, details_json) VALUES (?, ?, ?, ?, ?)",
        (_iso(start + timedelta(minutes=70)), "intraday", "missed_run",
         "intraday: нет успешного запуска 30 мин (порог 15 мин)",
         '{"age_minutes": 30.0, "threshold_minutes": 15}'),
    )

    conn.commit()
    return db_path, conn


def close_demo_db(conn, db_path: Path) -> None:
    conn.close()
