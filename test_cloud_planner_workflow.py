from pathlib import Path


def test_scheduled_cloud_planner_is_opt_in_and_main_only():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    assert 'cron: "*/5 * * * *"' in workflow
    assert "vars.GEOLINK_ENABLE_CLOUD_PLANNER" in workflow
    assert "secrets.GEOLINK_DATABASE_URL" in workflow
    assert "if: github.ref == 'refs/heads/main'" in workflow
    assert 'GEOLINK_ALLOW_PAID_CALLS: "false"' in workflow
    assert "python -m cloud_planner_service run --max-cycles 1" in workflow
    assert "concurrency:" in workflow
    assert "cancel-in-progress: false" in workflow


def test_scheduled_cloud_planner_allows_only_explicit_free_openrouter_model():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    assert "vars.GEOLINK_PLANNER_MODEL" in workflow
    assert "secrets.OPENROUTER_API_KEY" in workflow
    assert '[[ "$model" != *:free || "$model" == "explicit-model:free" ]]' in workflow
    assert 'echo "selection=openrouter/$model"' in workflow
    assert 'echo "free_enabled=false"' in workflow
    assert 'GEOLINK_PLANNER_MODEL: ${{ steps.config.outputs.selection }}' in workflow
    assert 'GEOLINK_ALLOW_PAID_CALLS: "false"' in workflow


def test_scheduled_cloud_planner_publishes_bounded_cycle_metrics():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    assert 'tee "$RUNNER_TEMP/geolink-planner-cycle.json"' in workflow
    assert "GITHUB_STEP_SUMMARY" in workflow
    assert "processed_goals" in workflow
    assert "completed_goals" in workflow
    assert "blocked_goals" in workflow
    assert "result.get('errors', 0)" in workflow


def test_cloud_planner_aligns_approved_worker_namespace_and_optional_executive_store():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    assert "GEOLINK_PROVIDER_APPROVAL_BACKEND" in workflow
    assert "GEOLINK_ENABLE_FREE_MODEL_WORKER" in workflow
    assert "GEOLINK_ENABLE_EXECUTIVE_SUPERVISOR" in workflow
    assert "Verify executive management schema migration" in workflow
    assert "migrations/20261223_executive_management.sql" in workflow


def test_cloud_planner_fails_closed_when_enabled_free_worker_is_not_ready():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    assert "Free-only Gemini worker is enabled but GEMINI_API_KEY is missing" in workflow
    assert "Free-only OpenRouter worker is enabled but OPENROUTER_API_KEY is missing" in workflow
    assert "Verify worker presence schema for enabled free worker" in workflow
    assert "migrations/20261222_worker_presence.sql" in workflow


def test_free_model_planner_inherits_task_scoped_approval_route_for_worker():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    assert (
        "GEOLINK_PROVIDER_APPROVAL_BACKEND: ${{ vars.GEOLINK_PROVIDER_APPROVAL_BACKEND || "
        "(vars.GEOLINK_ENABLE_FREE_MODEL_WORKER == 'true' && 'postgresql' || 'none') }}"
    ) in workflow


def test_scheduled_planner_uses_same_provider_as_the_free_worker():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    assert "FREE_WORKER_PROVIDER: ${{ vars.GEOLINK_FREE_WORKER_PROVIDER }}" in workflow
    assert "GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}" in workflow
    assert 'worker_provider="gemini"' in workflow
    assert 'GEOLINK_WORKER_PROVIDER: ${{ steps.config.outputs.worker_provider }}' in workflow
    assert "GEOLINK_FREE_WORKER_PROVIDER must be gemini or openrouter." in workflow
