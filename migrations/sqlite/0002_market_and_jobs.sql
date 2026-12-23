-- 0002_market_and_jobs.sql — рыночные снимки, история цен, сделки, суточные факты, задания

CREATE TABLE IF NOT EXISTS market_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL,
    outcome_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    side TEXT NOT NULL,                  -- 'YES' | 'NO'
    fetched_at TEXT NOT NULL,
    source_ts TEXT,                      -- timestamp книги (мс, как пришёл)
    book_hash TEXT,
    best_bid TEXT,
    best_ask TEXT,
    bids_json TEXT NOT NULL,
    asks_json TEXT NOT NULL,
    UNIQUE (event_id, token_id, fetched_at)
);
CREATE INDEX IF NOT EXISTS idx_ms_event ON market_snapshots(event_id, fetched_at);

CREATE TABLE IF NOT EXISTS market_price_points (
    token_id TEXT NOT NULL,
    event_id TEXT,
    outcome_id TEXT,
    as_of TEXT NOT NULL,                 -- момент, на который запрошена цена (UTC)
    ts INTEGER,                          -- timestamp точки из API
    price TEXT,
    resolution_seconds INTEGER,
    fetched_at TEXT NOT NULL,
    raw_sha256 TEXT,
    PRIMARY KEY (token_id, as_of)
);
CREATE INDEX IF NOT EXISTS idx_mpp_event ON market_price_points(event_id);

CREATE TABLE IF NOT EXISTS market_trades (
    trade_key TEXT PRIMARY KEY,          -- sha256 от ключевых полей сделки
    event_id TEXT,
    condition_id TEXT,
    token_id TEXT,
    side TEXT,
    size TEXT,
    price TEXT,
    traded_at_ts INTEGER,
    wallet TEXT,
    fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trades_condition ON market_trades(condition_id);

CREATE TABLE IF NOT EXISTS daily_actuals (
    station_id TEXT NOT NULL,
    date TEXT NOT NULL,                  -- локальная дата (America/New_York)
    tmax_f TEXT NOT NULL,
    n_values INTEGER,
    max_time_local TEXT,
    source TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    raw_sha256 TEXT,
    PRIMARY KEY (station_id, date)
);

CREATE TABLE IF NOT EXISTS job_runs (
    job_name TEXT NOT NULL,
    run_key TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,                -- RUNNING | success | partial | failed
    counters_json TEXT,
    error TEXT,
    PRIMARY KEY (job_name, run_key)
);
