from pathlib import Path


WORKFLOW = Path(".github/workflows/postgres-approval-schema-migration.yml")
DOC = Path("docs/postgres-approval-schema-rollout.md")


def test_approval_schema_migration_is_manual_main_only_and_explicitly_confirmed():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in source
    assert "confirm_apply" in source
    assert "inputs.confirm_apply == 'YES'" in source
    assert "github.ref == 'refs/heads/main'" in source
    assert "github.run_attempt" in source
    assert "GEOLINK_SCHEMA_MIGRATOR_ALLOWLIST" in source
    assert "secrets.GEOLINK_DATABASE_URL" in source
    assert "migrations/20261223_postgres_tool_approvals.sql" in source
    assert "pull_request:" not in source
    assert "schedule:" not in source
    assert "RAISE EXCEPTION" in source


def test_rollout_document_does_not_claim_automatic_cutover():
    source = DOC.read_text(encoding="utf-8")
    assert "manual-only" in source
    assert "does not migrate existing SQLite records" in source
    assert "controlled worker deployment" in source
