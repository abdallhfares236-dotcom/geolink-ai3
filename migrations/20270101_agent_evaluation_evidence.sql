-- Durable specialist evaluation evidence; apply with a schema-owner role.
BEGIN;

CREATE TABLE IF NOT EXISTS geolink_agent_evaluation_evidence (
    record_id VARCHAR(160) PRIMARY KEY,
    agent_id VARCHAR(120) NOT NULL,
    source VARCHAR(40) NOT NULL CHECK (
        source IN ('mock_simulation','production_task','unit_test','integration_test','human_review')
    ),
    passed BOOLEAN NOT NULL,
    verified BOOLEAN NOT NULL,
    evidence_ref TEXT NOT NULL DEFAULT '',
    observed_at TEXT NOT NULL,
    CHECK (verified IS FALSE OR length(trim(evidence_ref)) > 0)
);

CREATE INDEX IF NOT EXISTS idx_geolink_agent_evaluation_agent_time
    ON geolink_agent_evaluation_evidence(agent_id, observed_at, record_id);

CREATE OR REPLACE FUNCTION geolink_reject_evaluation_evidence_mutation()
RETURNS trigger LANGUAGE plpgsql AS '
BEGIN
    RAISE EXCEPTION ''evaluation evidence is append-only'';
END;
';

DROP TRIGGER IF EXISTS trg_geolink_evaluation_evidence_immutable
    ON geolink_agent_evaluation_evidence;
CREATE TRIGGER trg_geolink_evaluation_evidence_immutable
BEFORE UPDATE OR DELETE ON geolink_agent_evaluation_evidence
FOR EACH ROW EXECUTE FUNCTION geolink_reject_evaluation_evidence_mutation();

DROP TRIGGER IF EXISTS trg_geolink_evaluation_evidence_no_truncate
    ON geolink_agent_evaluation_evidence;
CREATE TRIGGER trg_geolink_evaluation_evidence_no_truncate
BEFORE TRUNCATE ON geolink_agent_evaluation_evidence
FOR EACH STATEMENT EXECUTE FUNCTION geolink_reject_evaluation_evidence_mutation();

COMMIT;
