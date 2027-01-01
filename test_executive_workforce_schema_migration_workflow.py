from pathlib import Path
import re
import textwrap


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
    assert "migrations/20261228_institutional_learning_ledger.sql" in workflow
    assert "migrations/20270101_agent_evaluation_evidence.sql" in workflow
    assert "geolink_institutional_learning_cycles" in workflow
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


def test_migration_workflow_embedded_python_heredocs_are_syntactically_valid():
    workflow = Path(
        ".github/workflows/executive-workforce-schema-migration.yml"
    ).read_text(encoding="utf-8")
    scripts = re.findall(
        r"(?ms)^          python - <<'PY'\n(.*?)^          PY\s*$",
        workflow,
    )

    assert len(scripts) == 3
    for index, source in enumerate(scripts):
        compile(textwrap.dedent(source), f"<executive-workforce-migration-{index}>", "exec")
    assert "python -m pip install -r requirements-dev.txt" in workflow
    assert "PSQL_MIGRATION_DATABASE_URL" in workflow
    assert "Grant and verify least-privilege runtime access" in workflow
    assert "GRANT USAGE ON SCHEMA" in workflow
    assert "has_table_privilege" in workflow
    assert "no DELETE, TRUNCATE, or DDL grants" in workflow
    grants = workflow.index("Grant and verify least-privilege runtime access")
    preflight = workflow.index("python -m scripts.postgres_schema_preflight")
    assert grants < preflight



def test_migration_workflow_verifies_durable_cycle_and_proves_dispatch_stayed_off():
    workflow = Path(
        ".github/workflows/executive-workforce-schema-migration.yml"
    ).read_text(encoding="utf-8")

    assert "Verify durable executive cycle postconditions without dispatch" in workflow
    assert "FROM geolink_executive_cycles" in workflow
    assert "WHERE cycle_id = :cycle_id" in workflow
    assert "Executive supervisor returned without a durable cycle record." in workflow
    assert "FROM geolink_executive_dispatches" in workflow
    assert "A dispatch receipt exists although dispatch was explicitly disabled." in workflow
    assert '"verification": "read_only"' in workflow
    assert 'GEOLINK_ENABLE_EXECUTIVE_DISPATCH: "false"' in workflow



def test_durable_cycle_readback_runs_after_supervision_and_is_read_only():
    workflow = Path(
        ".github/workflows/executive-workforce-schema-migration.yml"
    ).read_text(encoding="utf-8")

    supervisor = workflow.index("run: python -m executive_supervisor")
    readback = workflow.index("Verify durable executive cycle postconditions without dispatch")
    assert supervisor < readback
    readback_block = workflow[readback:]
    assert 'GEOLINK_SUPERVISION_CYCLE_ID: schema-migration-${{ github.run_id }}-${{ github.run_attempt }}' in readback_block
    assert "engine.connect()" in readback_block
    assert "engine.begin()" not in readback_block
    assert "INSERT INTO" not in readback_block
    assert "UPDATE " not in readback_block
    assert "DELETE FROM" not in readback_block
