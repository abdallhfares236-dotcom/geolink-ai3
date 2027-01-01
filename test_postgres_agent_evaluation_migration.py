from pathlib import Path


def test_agent_evaluation_migration_is_append_only_and_excludes_mock_by_policy():
    migration = Path(
        "migrations/20270101_agent_evaluation_evidence.sql"
    ).read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS geolink_agent_evaluation_evidence" in migration
    assert "record_id VARCHAR(160) PRIMARY KEY" in migration
    assert "CHECK (verified IS FALSE OR length(trim(evidence_ref)) > 0)" in migration
    assert "CREATE TRIGGER trg_geolink_evaluation_evidence_immutable" in migration
    assert "BEFORE UPDATE OR DELETE" in migration
    assert "BEFORE TRUNCATE" in migration
    assert "evaluation evidence is append-only" in migration
    assert "mock_simulation" in migration
