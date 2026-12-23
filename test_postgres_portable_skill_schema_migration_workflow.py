from pathlib import Path


def test_portable_skill_schema_migration_is_manual_main_only_and_confirmed():
    workflow = Path(".github/workflows/postgres-portable-skill-schema-migration.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert 'default: "NO"' in workflow
    assert 'inputs.confirm_apply == \'YES\'' in workflow
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "GITHUB_EVENT_NAME" not in workflow  # only workflow_dispatch can start this workflow
    assert "GEOLINK_DATABASE_URL" in workflow
    assert "GEOLINK_SCHEMA_MIGRATOR_ALLOWLIST" in workflow
    assert 'github.run_attempt' in workflow
    assert 'github.actor' in workflow
    assert 'github.triggering_actor' in workflow
    assert "migrations/20261223_portable_skill_catalog.sql" in workflow
    assert "geolink_portable_skills" in workflow
    assert "idx_geolink_portable_skills_status_updated" in workflow
    assert "column_name='skill_content'" in workflow
    assert "pull_request:" not in workflow
    assert "schedule:" not in workflow
