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


def test_free_model_planner_routes_tasks_to_task_scoped_approval_queue():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    assert 'echo "approval_backend=postgresql" >> "$GITHUB_OUTPUT"' in workflow
    assert 'echo "approval_backend=none" >> "$GITHUB_OUTPUT"' in workflow
    assert "GEOLINK_PROVIDER_APPROVAL_BACKEND: ${{ steps.config.outputs.approval_backend }}" in workflow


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
