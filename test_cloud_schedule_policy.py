from pathlib import Path


def test_cloud_pulse_health_check_runs_hourly():
    workflow = Path(".github/workflows/geolink-cloud-pulse.yml").read_text(encoding="utf-8")
    assert 'cron: "23 * * * *"' in workflow
    assert "python -m compileall -q ." in workflow
    assert "python -m pytest -q" in workflow


def test_planner_and_worker_are_reusable_children_not_duplicate_cron_sessions():
    planner = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    worker = Path(".github/workflows/free-model-cloud-worker.yml").read_text(encoding="utf-8")
    scheduler = Path(".github/workflows/cloud-control-plane-scheduler.yml").read_text(encoding="utf-8")
    assert "workflow_call:" in planner
    assert "workflow_call:" in worker
    assert "schedule:" not in planner
    assert "schedule:" not in worker
    assert 'cron: "2,12,22,32,42,52 * * * *"' in scheduler
    assert "Process one bounded planner cycle" in planner
    assert "Process only task-approved free-model work" in worker

def test_scheduled_cloud_evolution_runs_every_six_hours_in_dry_run():
    workflow = Path(".github/workflows/cloud-evolution.yml").read_text(encoding="utf-8")
    assert 'cron: "23 */6 * * *"' in workflow
    assert "EVOLUTION_DRY_RUN: ${{ github.event_name == 'schedule' || inputs.enable_model_calls != true }}" in workflow


def test_central_scheduler_calls_reusable_workflows_and_has_bounded_bootstrap():
    scheduler = Path(".github/workflows/cloud-control-plane-scheduler.yml").read_text(encoding="utf-8")
    planner = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    worker = Path(".github/workflows/free-model-cloud-worker.yml").read_text(encoding="utf-8")
    pulse = Path(".github/workflows/geolink-cloud-pulse.yml").read_text(encoding="utf-8")
    supervisor = Path(".github/workflows/executive-supervisor.yml").read_text(encoding="utf-8")
    assert "workflow_call:" in planner
    assert "workflow_call:" in worker
    assert 'max_tasks: "1"' in scheduler
    assert 'max_runtime_seconds: "120"' in scheduler
    assert "needs: planner" not in scheduler
    assert "if: always()" not in scheduler
    assert "ops/central-scheduler-kickoff.txt" in scheduler
    assert 'cron: "2,12,22,32,42,52 * * * *"' in scheduler
    assert 'workflows: ["GeoLink Cloud Control Plane Scheduler"]' in pulse
    assert "scheduled-cloud-health:" in pulse
    assert "ops/central-scheduler-kickoff.txt" in supervisor
    assert supervisor.count("\n  push:") == 1


def test_push_bootstrap_does_not_run_recurring_schedule_health_assertion():
    pulse = Path(".github/workflows/geolink-cloud-pulse.yml").read_text(encoding="utf-8")
    assert "if: github.ref == 'refs/heads/main' && github.event_name == 'schedule'" in pulse
    assert "scheduled-cloud-health:" in pulse
    assert "github.event.workflow_run.event == 'schedule'" in pulse
