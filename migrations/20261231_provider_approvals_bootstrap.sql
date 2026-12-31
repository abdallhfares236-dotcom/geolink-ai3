-- GeoLink provider approval schema bootstrap.
-- Apply with an authorized PostgreSQL schema-owner role before enabling
-- the provider-approval admin workflow or free-model worker.
BEGIN;

CREATE TABLE IF NOT EXISTS geolink_provider_approvals (
    task_id VARCHAR(128) PRIMARY KEY,
    approval_id VARCHAR(120) NOT NULL UNIQUE,
    approved_by VARCHAR(120) NOT NULL,
    allowed_providers_json TEXT NOT NULL,
    allowed_models_json TEXT NOT NULL,
    allow_paid_calls BOOLEAN NOT NULL DEFAULT FALSE,
    allow_free_calls BOOLEAN NOT NULL DEFAULT FALSE,
    status VARCHAR(16) NOT NULL
        CHECK (status IN ('approved', 'revoked', 'expired')),
    reason VARCHAR(500) NOT NULL DEFAULT '',
    created_at DOUBLE PRECISION NOT NULL,
    expires_at DOUBLE PRECISION NOT NULL,
    revoked_at DOUBLE PRECISION,
    revoked_by VARCHAR(120)
);

ALTER TABLE geolink_provider_approvals
    ALTER COLUMN task_id TYPE VARCHAR(128);

ALTER TABLE geolink_provider_approvals
    ADD COLUMN IF NOT EXISTS revoked_by VARCHAR(120);

CREATE INDEX IF NOT EXISTS idx_geolink_provider_approvals_status_expiry
    ON geolink_provider_approvals(status, expires_at);

COMMIT;
