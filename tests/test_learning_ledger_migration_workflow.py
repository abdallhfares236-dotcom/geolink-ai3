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
