-- 0003_decisions_paper.sql — решения, виртуальные заявки, исполнения и журнал средств

CREATE TABLE IF NOT EXISTS decisions (
    decision_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    decision_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    status TEXT NOT NULL,                -- PAPER_ORDER | NO_TRADE
    reasons_json TEXT,
    requested_size INTEGER,
    best_outcome_id TEXT,
    edge TEXT,
    ev TEXT,
    worst_loss TEXT,
    inputs_json TEXT,
    payload_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_decisions_event ON decisions(event_id, decision_at);

CREATE TABLE IF NOT EXISTS paper_orders (
    order_id TEXT PRIMARY KEY,
    decision_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    outcome_id TEXT NOT NULL,
    side TEXT NOT NULL,                  -- YES
    requested_size INTEGER NOT NULL,
    limit_price TEXT,
    status TEXT NOT NULL,                -- FILLED | PARTIAL | NOT_FILLED
    filled INTEGER NOT NULL DEFAULT 0,
    cost TEXT,
    fee TEXT,
    total_cost TEXT,
    vwap TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_fills (
    order_id TEXT NOT NULL,
    level INTEGER NOT NULL,
    price TEXT NOT NULL,
    size TEXT NOT NULL,
    PRIMARY KEY (order_id, level)
);

CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    entry_type TEXT NOT NULL,            -- DEPOSIT | BUY | FEE | SETTLEMENT | ADJUST
    order_id TEXT,
    event_id TEXT,
    amount TEXT NOT NULL,
    balance_after TEXT NOT NULL,
    note TEXT
);
