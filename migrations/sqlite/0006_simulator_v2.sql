-- 0006_simulator_v2.sql — учёт расчётов бумажных заявок (симулятор v2, reconcile)

CREATE TABLE IF NOT EXISTS order_settlements (
    order_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    status TEXT NOT NULL,               -- RESOLVED | VOID | DISPUTED | MISSING | AMBIGUOUS
    winner_outcome_id TEXT,
    payout TEXT,                        -- выплата по позиции, $ (NULL для статусов без расчёта)
    pnl TEXT,                           -- payout - total_cost (NULL для статусов без расчёта)
    ledger_entry_id INTEGER,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ordersettlement_event ON order_settlements(event_id);
