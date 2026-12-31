from pathlib import Path


def test_provider_approval_schema_migration_is_explicit_bounded_and_verified():
    workflow = Path(
        ".github/workflows/provider-approval-schema-migration.yml"
    ).read_text(encoding="utf-8")

    assert "workflow_dispatch:" in workflow
    assert "confirm_migration" in workflow
    assert "default: false" in workflow
    assert "if: github.ref == 'refs/heads/main'" in workflow
    assert "GEOLINK_PROVIDER_APPROVER_ALLOWLIST" in workflow
    assert "GEOLINK_DATABASE_URL: ${{ secrets.GEOLINK_DATABASE_URL }}" in workflow
    assert 'SET LOCAL lock_timeout = \'5s\'' in workflow
    assert "migrations/20261231_provider_approvals_bootstrap.sql" in workflow
    assert "Provider approval schema verification failed" in workflow
    assert "provider_approvals_granted" in workflow
    assert "tasks_executed" in workflow
    assert "OPENROUTER_API_KEY" not in workflow
    assert "allow_paid_calls" not in workflow
