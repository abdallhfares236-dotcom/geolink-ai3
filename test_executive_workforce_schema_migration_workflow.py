from pathlib import Path


def test_executive_workforce_migration_is_manual_explicit_and_allowlisted():
    workflow = Path(
        ".github/workflows/executive-workforce-schema-migration.yml"
    ).read_text(encoding="utf-8")

    assert "workflow_dispatch:" in workflow
    assert 'default: "NO"' in workflow
    assert 'inputs.confirm_apply == \'YES\'' in workflow
    assert "GEOLINK_SCHEMA_MIGRATOR_ALLOWLIST" in workflow
    assert "github.triggering_actor" in workflow
    assert "RUN_ATTEMPT" not in workflow
    assert "GEOLINK_SCHEMA_OWNER_DATABASE_URL" in workflow
    assert "current schema owner or a superuser" in workflow
    assert "no DDL was attempted" in workflow


def test_executive_workforce_migration_applies_only_reviewed_idempotent_files():
    workflow = Path(
        ".github/workflows/executive-workforce-schema-migration.yml"
    ).read_text(encoding="utf-8")

    assert "migrations/20261223_executive_management.sql" in workflow
    assert "migrations/20270101_agent_evaluation_evidence.sql" in workflow
    assert "geolink_executive_cycles" in workflow
    assert "geolink_executive_dispatches" in workflow
    assert "geolink_workforce_lifecycle_events" in workflow
    assert "geolink_agent_evaluation_evidence" in workflow
    assert "trg_geolink_evaluation_evidence_immutable" in workflow
    assert "trg_geolink_evaluation_evidence_no_truncate" in workflow


def test_migration_preflights_then_runs_supervisor_without_dispatch():
    workflow = Path(
        ".github/workflows/executive-workforce-schema-migration.yml"
    ).read_text(encoding="utf-8")

    preflight = workflow.index("python -m scripts.postgres_schema_preflight")
    supervisor = workflow.index("python -m executive_supervisor")
    assert preflight < supervisor
    assert 'GEOLINK_ENABLE_EXECUTIVE_DISPATCH: "false"' in workflow
