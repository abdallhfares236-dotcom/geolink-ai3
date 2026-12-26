CREATE TABLE IF NOT EXISTS geolink_schema_migrations (
    version VARCHAR(120) PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS geolink_tool_execution_idempotency (
    idempotency_key VARCHAR(64) PRIMARY KEY,
    tool_name VARCHAR(64) NOT NULL,
    actor_id VARCHAR(256) NOT NULL,
    actor_role VARCHAR(64) NOT NULL,
    arguments_hash VARCHAR(64) NOT NULL,
    definition_hash VARCHAR(64) NOT NULL,
    status VARCHAR(16) NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
    result_json TEXT,
    created_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tool_execution_idempotency_status
    ON geolink_tool_execution_idempotency(status, updated_at);
INSERT INTO geolink_schema_migrations(version)
VALUES ('20261226_tool_idempotency_v1')
ON CONFLICT (version) DO NOTHING;
