-- Shared PostgreSQL approval records used by admin workflows and skill lifecycle.
-- Apply using a schema-owner role during a controlled migration.
BEGIN;

CREATE TABLE IF NOT EXISTS geolink_tool_approvals (
    request_id VARCHAR(36) PRIMARY KEY,
    tool_name VARCHAR(64) NOT NULL,
    actor_role VARCHAR(128) NOT NULL,
    requested_by VARCHAR(128) NOT NULL,
    arguments_digest CHAR(64) NOT NULL
        CHECK (arguments_digest ~ '^[a-f0-9]{64}$'),
    definition_digest CHAR(64) NOT NULL
        CHECK (definition_digest ~ '^[a-f0-9]{64}$'),
    status VARCHAR(16) NOT NULL
        CHECK (status IN ('pending','approved','rejected','expired','consumed')),
    requested_at DOUBLE PRECISION NOT NULL,
    expires_at DOUBLE PRECISION NOT NULL,
    decided_by VARCHAR(128),
    decided_role VARCHAR(32),
    decided_at DOUBLE PRECISION,
    decision_reason VARCHAR(500),
    consumed_at DOUBLE PRECISION,
    CHECK (expires_at > requested_at)
);

CREATE INDEX IF NOT EXISTS idx_geolink_tool_approvals_status_expiry
    ON geolink_tool_approvals(status, expires_at);
CREATE INDEX IF NOT EXISTS idx_geolink_tool_approvals_requested_at
    ON geolink_tool_approvals(requested_at DESC);

COMMIT;
