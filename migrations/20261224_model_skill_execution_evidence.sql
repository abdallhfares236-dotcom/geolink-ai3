-- Append-only, privacy-preserving evidence for model executions using portable skills.
BEGIN;

CREATE TABLE IF NOT EXISTS geolink_model_skill_execution_evidence (
    event_id VARCHAR(200) PRIMARY KEY,
    task_id VARCHAR(200) NOT NULL,
    worker_id VARCHAR(120) NOT NULL,
    provider_id VARCHAR(80) NOT NULL,
    model_id VARCHAR(200),
    objective_sha256 CHAR(64) NOT NULL CHECK (objective_sha256 ~ '^[a-f0-9]{64}$'),
    skill_context_sha256 CHAR(64) CHECK (
        skill_context_sha256 IS NULL OR skill_context_sha256 ~ '^[a-f0-9]{64}$'
    ),
    selected_skills_json TEXT NOT NULL,
    result_sha256 CHAR(64) NOT NULL CHECK (result_sha256 ~ '^[a-f0-9]{64}$'),
    outcome VARCHAR(32) NOT NULL CHECK (outcome IN ('completed','failed')),
    evidence_sha256 CHAR(64) NOT NULL CHECK (evidence_sha256 ~ '^[a-f0-9]{64}$'),
    recorded_at VARCHAR(40) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_geolink_model_skill_evidence_task
    ON geolink_model_skill_execution_evidence(task_id, recorded_at);

CREATE OR REPLACE FUNCTION geolink_reject_model_skill_evidence_mutation()
RETURNS trigger LANGUAGE plpgsql AS $geolink$
BEGIN
    RAISE EXCEPTION 'model skill execution evidence is append-only';
END;
$geolink$;

DROP TRIGGER IF EXISTS trg_geolink_model_skill_evidence_immutable
    ON geolink_model_skill_execution_evidence;
CREATE TRIGGER trg_geolink_model_skill_evidence_immutable
    BEFORE UPDATE OR DELETE ON geolink_model_skill_execution_evidence
    FOR EACH ROW EXECUTE FUNCTION geolink_reject_model_skill_evidence_mutation();

DROP TRIGGER IF EXISTS trg_geolink_model_skill_evidence_no_truncate
    ON geolink_model_skill_execution_evidence;
CREATE TRIGGER trg_geolink_model_skill_evidence_no_truncate
    BEFORE TRUNCATE ON geolink_model_skill_execution_evidence
    FOR EACH STATEMENT EXECUTE FUNCTION geolink_reject_model_skill_evidence_mutation();

COMMIT;
