-- Durable, immutable-by-API institutional training-cycle evidence.
-- Apply explicitly with a PostgreSQL schema-owner role; runtime code never runs DDL.
BEGIN;

CREATE TABLE IF NOT EXISTS geolink_institutional_learning_cycles (
    cycle_id VARCHAR(160) PRIMARY KEY,
    content_hash VARCHAR(64) NOT NULL,
    report_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_geolink_learning_cycles_created
    ON geolink_institutional_learning_cycles(created_at DESC, cycle_id ASC);

COMMIT;
