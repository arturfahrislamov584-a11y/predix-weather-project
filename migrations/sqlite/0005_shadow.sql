-- 0005_shadow.sql — теневой режим: вид снимка стакана (bbo|full), алерты заданий, индексы

ALTER TABLE market_snapshots ADD COLUMN snapshot_kind TEXT NOT NULL DEFAULT 'full';

CREATE INDEX IF NOT EXISTS idx_ms_event_kind ON market_snapshots(event_id, snapshot_kind, fetched_at);
CREATE INDEX IF NOT EXISTS idx_mpp_asof ON market_price_points(as_of);
CREATE INDEX IF NOT EXISTS idx_jobruns_name ON job_runs(job_name, started_at);

CREATE TABLE IF NOT EXISTS job_alerts (
    alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    job_name TEXT NOT NULL,
    kind TEXT NOT NULL,                  -- missed_run | failed_run
    message TEXT,
    details_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_alerts_job ON job_alerts(job_name, created_at);
