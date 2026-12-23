-- 0001_init.sql — реестр Predix Weather, этап 1 (SQLite; порт на PostgreSQL — отдельным файлом)
-- Деньги/цены/значения хранятся как точные десятичные строки (TEXT), время — ISO 8601 UTC.

CREATE TABLE IF NOT EXISTS stations (
    station_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    elevation_m REAL,
    timezone TEXT NOT NULL,
    active_from TEXT,
    active_to TEXT,
    external_ids_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resolution_profiles (
    profile_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    station_id TEXT NOT NULL REFERENCES stations(station_id),
    product TEXT NOT NULL,
    unit TEXT NOT NULL,
    precision INTEGER NOT NULL,
    rounding TEXT,
    aggregation TEXT NOT NULL,
    day_boundary TEXT NOT NULL,
    status TEXT NOT NULL,
    label_validation TEXT NOT NULL,
    rules_url TEXT,
    rules_text TEXT,
    rules_text_sha256 TEXT,
    verified_by TEXT,
    effective_from TEXT,
    effective_to TEXT,
    profile_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (profile_id, version)
);

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,              -- '<venue>:<venue_event_id>'
    venue TEXT NOT NULL,
    venue_event_id TEXT NOT NULL,
    series_id TEXT,
    series_slug TEXT,
    slug TEXT,
    title TEXT,
    station_id TEXT NOT NULL REFERENCES stations(station_id),
    profile_id TEXT NOT NULL,
    profile_version INTEGER NOT NULL,
    start_at TEXT,
    end_at TEXT,
    closed INTEGER NOT NULL DEFAULT 0,
    closed_time TEXT,
    rules_hash TEXT,
    description TEXT,
    outcomes_count INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    raw_sha256 TEXT,
    UNIQUE (venue, venue_event_id),
    FOREIGN KEY (profile_id, profile_version) REFERENCES resolution_profiles(profile_id, version)
);

CREATE TABLE IF NOT EXISTS outcomes (
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    outcome_id TEXT NOT NULL,               -- Polymarket market_id
    label TEXT NOT NULL,
    question TEXT,
    lower TEXT,
    upper TEXT,
    lower_inclusive INTEGER,
    upper_inclusive INTEGER,
    unit TEXT,
    sort_order INTEGER,
    market_id TEXT,
    condition_id TEXT,
    token_yes TEXT,
    token_no TEXT,
    tick_size TEXT,
    min_order_size TEXT,
    volume TEXT,
    neg_risk INTEGER,
    fees_enabled INTEGER,
    fee_rate TEXT,
    fee_taker_only INTEGER,
    accepting_orders INTEGER,
    closed INTEGER,
    winner TEXT,
    resolution_source TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (event_id, outcome_id)
);

CREATE TABLE IF NOT EXISTS settlements (
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,
    final_value TEXT,
    unit TEXT,
    computed_outcome_id TEXT,
    official_winner_outcome_id TEXT,
    source TEXT,
    published_at TEXT,
    received_at TEXT NOT NULL,
    evidence_url TEXT,
    discrepancy_reason TEXT,
    PRIMARY KEY (event_id, version)
);

CREATE TABLE IF NOT EXISTS raw_objects (
    sha256 TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    product TEXT NOT NULL,
    url TEXT,
    status INTEGER,
    fetched_at TEXT,
    content_type TEXT,
    bytes INTEGER,
    uri TEXT,
    registered_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS forecast_runs (
    source TEXT NOT NULL,
    model TEXT NOT NULL,
    run_time TEXT NOT NULL,
    product TEXT NOT NULL,
    latitude REAL,
    longitude REAL,
    first_seen_at TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    raw_sha256 TEXT,
    values_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'INGESTED',
    PRIMARY KEY (source, model, run_time, product)
);

CREATE TABLE IF NOT EXISTS forecast_values (
    source TEXT NOT NULL,
    model TEXT NOT NULL,
    run_time TEXT NOT NULL,
    valid_time TEXT NOT NULL,
    point TEXT NOT NULL,
    variable TEXT NOT NULL,
    value TEXT NOT NULL,
    unit TEXT NOT NULL,
    horizon_hours REAL,
    ingested_at TEXT NOT NULL,
    raw_sha256 TEXT,
    PRIMARY KEY (source, model, run_time, point, variable, valid_time)
);

CREATE TABLE IF NOT EXISTS observations (
    station_id TEXT NOT NULL,
    source TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    variable TEXT NOT NULL,
    revision INTEGER NOT NULL,
    value TEXT NOT NULL,
    unit TEXT NOT NULL,
    preliminary INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    raw_sha256 TEXT,
    PRIMARY KEY (station_id, source, observed_at, variable, revision)
);

CREATE TABLE IF NOT EXISTS experiments (
    experiment_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    hypothesis TEXT NOT NULL,
    primary_metric TEXT,
    baseline_model TEXT,
    period TEXT,
    stations TEXT,
    horizons TEXT,
    data_versions TEXT,
    features TEXT,
    params_json TEXT,
    seed INTEGER,
    success_criterion TEXT,
    viewed_periods TEXT,
    variants_viewed INTEGER,
    metrics_json TEXT,
    errors TEXT,
    decision TEXT,
    notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_events_series_end ON events(series_id, end_at);
CREATE INDEX IF NOT EXISTS idx_outcomes_condition ON outcomes(condition_id);
CREATE INDEX IF NOT EXISTS idx_obs_lookup ON observations(station_id, variable, observed_at);
CREATE INDEX IF NOT EXISTS idx_fv_valid ON forecast_values(model, valid_time);
