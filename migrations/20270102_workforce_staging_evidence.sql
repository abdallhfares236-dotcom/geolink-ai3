-- Independent, append-only evidence produced by the protected staging workflow.
-- Apply only through the guarded schema-owner migration workflow.
BEGIN;

CREATE TABLE IF NOT EXISTS geolink_workforce_staging_evidence (
    proposal_id VARCHAR(160) NOT NULL
        REFERENCES geolink_workforce_proposals(proposal_id) ON DELETE RESTRICT,
    evidence_type VARCHAR(32) NOT NULL CHECK (
        evidence_type IN ('evaluation','security','license','sandbox')
    ),
    run_id VARCHAR(32) NOT NULL,
    head_sha VARCHAR(40) NOT NULL CHECK (head_sha ~ '^[0-9a-f]{40}$'),
    workflow_path VARCHAR(200) NOT NULL,
    passed BOOLEAN NOT NULL,
    verified BOOLEAN NOT NULL,
    evidence_sha256 VARCHAR(64) NOT NULL CHECK (evidence_sha256 ~ '^[0-9a-f]{64}$'),
    evidence_json TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (proposal_id, evidence_type, run_id),
    CHECK (verified IS FALSE OR passed IS TRUE)
);

CREATE INDEX IF NOT EXISTS idx_geolink_workforce_staging_evidence_run
    ON geolink_workforce_staging_evidence(proposal_id, run_id, created_at DESC);

CREATE OR REPLACE FUNCTION geolink_reject_workforce_staging_evidence_mutation()
RETURNS trigger LANGUAGE plpgsql AS '
BEGIN
    RAISE EXCEPTION ''workforce staging evidence is append-only'';
END;
';

DROP TRIGGER IF EXISTS trg_geolink_workforce_staging_evidence_immutable
    ON geolink_workforce_staging_evidence;
CREATE TRIGGER trg_geolink_workforce_staging_evidence_immutable
BEFORE UPDATE OR DELETE ON geolink_workforce_staging_evidence
FOR EACH ROW EXECUTE FUNCTION geolink_reject_workforce_staging_evidence_mutation();

DROP TRIGGER IF EXISTS trg_geolink_workforce_staging_evidence_no_truncate
    ON geolink_workforce_staging_evidence;
CREATE TRIGGER trg_geolink_workforce_staging_evidence_no_truncate
BEFORE TRUNCATE ON geolink_workforce_staging_evidence
FOR EACH STATEMENT EXECUTE FUNCTION geolink_reject_workforce_staging_evidence_mutation();

COMMIT;
