from pathlib import Path

import yaml


def test_guarded_schema_migration_applies_and_verifies_durable_learning_ledger():
    workflow = yaml.safe_load(
        Path(".github/workflows/executive-workforce-schema-migration.yml").read_text(
            encoding="utf-8"
        )
    )
    steps = workflow["jobs"]["migrate"]["steps"]
    migration = next(
        step for step in steps
        if step["name"] == "Apply reviewed durable institutional learning ledger migration"
    )
    assert "migrations/20261228_institutional_learning_ledger.sql" in migration["run"]

    verification = next(
        step for step in steps
        if step["name"] == "Verify all executive and evaluation schema objects"
    )
    assert "geolink_institutional_learning_cycles" in verification["run"]

    grants = next(
        step for step in steps
        if step["name"] == "Grant and verify least-privilege runtime access"
    )
    assert '"geolink_institutional_learning_cycles": ("SELECT", "INSERT")' in grants["run"]
    assert '"DELETE"' not in grants["run"].split("tables = {", 1)[1].split("try:", 1)[0]


def test_learning_ledger_migration_remains_operator_gated_and_transactional():
    migration = Path("migrations/20261228_institutional_learning_ledger.sql").read_text(
        encoding="utf-8"
    )
    assert migration.strip().startswith("--")
    assert "BEGIN;" in migration
    assert "COMMIT;" in migration
    assert "CREATE TABLE IF NOT EXISTS geolink_institutional_learning_cycles" in migration

    workflow = yaml.safe_load(
        Path(".github/workflows/executive-workforce-schema-migration.yml").read_text(
            encoding="utf-8"
        )
    )
    dispatch = workflow.get("on", workflow.get(True))["workflow_dispatch"]
    assert dispatch["inputs"]["confirm_apply"]["options"] == ["NO", "YES"]
    assert workflow["jobs"]["migrate"]["if"].endswith("inputs.confirm_apply == 'YES'")


def test_guarded_schema_migration_applies_and_verifies_workforce_staging_evidence():
    workflow = yaml.safe_load(
        Path(".github/workflows/executive-workforce-schema-migration.yml").read_text(
            encoding="utf-8"
        )
    )
    steps = workflow["jobs"]["migrate"]["steps"]
    staging_steps = [
        step for step in steps
        if step["name"] == "Apply reviewed independent workforce staging evidence migration"
    ]
    assert len(staging_steps) == 1
    assert "migrations/20270102_workforce_staging_evidence.sql" in staging_steps[0]["run"]

    verification = next(
        step for step in steps
        if step["name"] == "Verify all executive and evaluation schema objects"
    )
    assert "geolink_workforce_staging_evidence" in verification["run"]
    assert "trg_geolink_workforce_staging_evidence_immutable" in verification["run"]
    assert "trg_geolink_workforce_staging_evidence_no_truncate" in verification["run"]

    grants = next(
        step for step in steps
        if step["name"] == "Grant and verify least-privilege runtime access"
    )
    assert '"geolink_workforce_staging_evidence": ("SELECT", "INSERT")' in grants["run"]
    assert '"DELETE"' not in grants["run"].split("tables = {", 1)[1].split("try:", 1)[0]


def test_workforce_staging_migration_is_append_only_and_transactional():
    migration = Path("migrations/20270102_workforce_staging_evidence.sql").read_text(
        encoding="utf-8"
    )
    assert migration.strip().startswith("--")
    assert "BEGIN;" in migration
    assert "COMMIT;" in migration
    assert "CREATE TABLE IF NOT EXISTS geolink_workforce_staging_evidence" in migration
    assert "BEFORE UPDATE OR DELETE" in migration
    assert "BEFORE TRUNCATE" in migration
    assert "ON DELETE RESTRICT" in migration


def test_staging_workflow_is_manual_main_only_and_never_calls_a_model():
    workflow = yaml.safe_load(
        Path(".github/workflows/workforce-staging-evidence.yml").read_text(
            encoding="utf-8"
        )
    )
    dispatch = workflow.get("on", workflow.get(True))["workflow_dispatch"]
    assert "proposal_id" in dispatch["inputs"]
    job = workflow["jobs"]["staging-evidence"]
    assert job["if"] == "github.ref == 'refs/heads/main'"
    text = "\n".join(step.get("run", "") for step in job["steps"])
    assert any(
        step.get("name") == "Verify staging evidence schema and least-privilege grants before running checks"
        for step in job["steps"]
    )
    assert "geolink_workforce_staging_evidence" in text
    assert "trg_geolink_workforce_staging_evidence_immutable" in text
    assert "has_table_privilege" in text
    assert "record_workforce_staging_evidence" in text
    assert "--manifest-path" in text
    assert "Upload immutable staging evaluation reports" in {
        step.get("name") for step in job["steps"]
    }
    assert "model/provider calls: none" in text.lower()
    assert "OPENROUTER_API_KEY" not in text
    assert "paid calls: none" in text.lower()
