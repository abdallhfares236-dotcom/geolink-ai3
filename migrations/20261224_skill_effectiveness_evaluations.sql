CREATE TABLE IF NOT EXISTS geolink_skill_effectiveness_evaluations (
    evaluation_id VARCHAR(200) PRIMARY KEY,
    benchmark_id VARCHAR(200) NOT NULL,
    baseline_revision VARCHAR(80) NOT NULL,
    candidate_revision VARCHAR(80) NOT NULL,
    status VARCHAR(40) NOT NULL CHECK (
        status IN ('candidate_improved','no_measured_improvement','insufficient_evidence')
    ),
    evaluation_json TEXT NOT NULL,
    evaluation_sha256 CHAR(64) NOT NULL CHECK (evaluation_sha256 ~ '^[a-f0-9]{64}$'),
    recorded_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_geolink_skill_effectiveness_benchmark
    ON geolink_skill_effectiveness_evaluations(benchmark_id, recorded_at, evaluation_id);

CREATE OR REPLACE FUNCTION geolink_reject_skill_effectiveness_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $geolink$
BEGIN
    RAISE EXCEPTION 'GeoLink skill effectiveness evaluations are append-only';
END;
$geolink$;

DROP TRIGGER IF EXISTS trg_geolink_skill_effectiveness_immutable
    ON geolink_skill_effectiveness_evaluations;
CREATE TRIGGER trg_geolink_skill_effectiveness_immutable
    BEFORE UPDATE OR DELETE ON geolink_skill_effectiveness_evaluations
    FOR EACH ROW EXECUTE FUNCTION geolink_reject_skill_effectiveness_mutation();

DROP TRIGGER IF EXISTS trg_geolink_skill_effectiveness_no_truncate
    ON geolink_skill_effectiveness_evaluations;
CREATE TRIGGER trg_geolink_skill_effectiveness_no_truncate
    BEFORE TRUNCATE ON geolink_skill_effectiveness_evaluations
    FOR EACH STATEMENT EXECUTE FUNCTION geolink_reject_skill_effectiveness_mutation();
