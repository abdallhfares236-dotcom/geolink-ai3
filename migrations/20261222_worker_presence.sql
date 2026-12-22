-- Explicit operator-applied migration for durable worker presence.
-- Apply with a schema-owner role during a controlled maintenance window.
BEGIN;
CREATE TABLE IF NOT EXISTS geolink_worker_presence (
    instance_id VARCHAR(36) PRIMARY KEY,
    worker_id VARCHAR(120) NOT NULL,
    hostname VARCHAR(255) NOT NULL,
    role VARCHAR(80) NOT NULL,
    model_provider VARCHAR(64) NOT NULL,
    task_types_json TEXT NOT NULL,
    capabilities_json TEXT NOT NULL,
    status VARCHAR(16) NOT NULL CHECK (status IN ('online','offline')),
    started_at DOUBLE PRECISION NOT NULL,
    last_seen_at DOUBLE PRECISION NOT NULL,
    lease_expires_at DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_geolink_worker_presence_lease
    ON geolink_worker_presence(status, lease_expires_at);
COMMIT;
