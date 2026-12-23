-- 0004_multicity.sql — реестр погодных серий и ключ города (location_key) в прогнозных выпусках

CREATE TABLE IF NOT EXISTS weather_series (
    series_id TEXT PRIMARY KEY,
    slug TEXT NOT NULL,
    title TEXT,
    kind TEXT NOT NULL,              -- daily_max_temp | daily_min_temp | rain | climate | hurricane
    city TEXT,
    station_id TEXT,
    profile_id TEXT,
    active INTEGER,
    recurrence TEXT,
    volume24hr_seen REAL,
    checked_at TEXT
);

-- forecast_runs: добавляем location_key (точка 'lat,lon', как в forecast_values.point) в первичный ключ
CREATE TABLE IF NOT EXISTS forecast_runs_v2 (
    source TEXT NOT NULL,
    model TEXT NOT NULL,
    location_key TEXT NOT NULL,
    run_time TEXT NOT NULL,
    product TEXT NOT NULL,
    latitude REAL,
    longitude REAL,
    first_seen_at TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    raw_sha256 TEXT,
    values_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'INGESTED',
    PRIMARY KEY (source, model, location_key, run_time, product)
);

INSERT OR IGNORE INTO forecast_runs_v2(
    source, model, location_key, run_time, product, latitude, longitude,
    first_seen_at, ingested_at, raw_sha256, values_count, status)
SELECT source, model,
       CAST(latitude AS TEXT) || ',' || CAST(longitude AS TEXT),
       run_time, product, latitude, longitude,
       first_seen_at, ingested_at, raw_sha256, values_count, status
FROM forecast_runs;

DROP TABLE forecast_runs;
ALTER TABLE forecast_runs_v2 RENAME TO forecast_runs;
