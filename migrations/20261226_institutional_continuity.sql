CREATE TABLE IF NOT EXISTS continuity_strategy (
    item_id VARCHAR(120) PRIMARY KEY,
    category VARCHAR(32) NOT NULL,
    title VARCHAR(240) NOT NULL,
    content TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 3 CHECK (priority BETWEEN 1 AND 5),
    status VARCHAR(16) NOT NULL,
    source_ref VARCHAR(500),
    updated_at VARCHAR(64) NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_continuity_strategy_status
    ON continuity_strategy(status, priority);
CREATE TABLE IF NOT EXISTS continuity_events (
    event_id BIGSERIAL PRIMARY KEY,
    category VARCHAR(32) NOT NULL,
    title VARCHAR(240) NOT NULL,
    detail TEXT NOT NULL,
    status VARCHAR(16) NOT NULL,
    evidence VARCHAR(1000),
    evidence_type VARCHAR(80),
    source_ref VARCHAR(500),
    verified_at VARCHAR(64),
    created_at VARCHAR(64) NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_continuity_events_created
    ON continuity_events(event_id DESC);
CREATE TABLE IF NOT EXISTS geolink_schema_migrations (
    version VARCHAR(120) PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
INSERT INTO geolink_schema_migrations(version)
VALUES ('20261226_institutional_continuity')
ON CONFLICT (version) DO NOTHING;
