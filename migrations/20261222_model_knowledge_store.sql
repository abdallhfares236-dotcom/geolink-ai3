-- Explicit operator-applied migration for model study provenance records.
-- Apply with a schema-owner role during a controlled maintenance window.
BEGIN;
CREATE TABLE IF NOT EXISTS geolink_model_studies (
    study_id VARCHAR(64) PRIMARY KEY,
    model_name VARCHAR(160) NOT NULL,
    family_id VARCHAR(64) NOT NULL,
    license_status VARCHAR(32) NOT NULL,
    study_json TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_geolink_model_studies_family
    ON geolink_model_studies(family_id, created_at DESC);
COMMIT;
