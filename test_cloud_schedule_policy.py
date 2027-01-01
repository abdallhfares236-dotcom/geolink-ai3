from pathlib import Path


def test_cloud_pulse_health_check_runs_hourly():
    workflow = Path(".github/workflows/geolink-cloud-pulse.yml").read_text(encoding="utf-8")
    assert 'cron: "23 * * * *"' in workflow
    assert "python -m compileall -q ." in workflow
    assert "python -m pytest -q" in workflow


def test_planner_and_worker_schedules_avoid_hour_boundary_and_remain_staggered():
    planner = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    worker = Path(".github/workflows/free-model-cloud-worker.yml").read_text(encoding="utf-8")
    assert 'cron: "3-58/5 * * * *"' in planner
    assert 'cron: "4-59/5 * * * *"' in worker
    assert "Process one bounded planner cycle" in planner
    assert "Process only task-approved free-model work" in worker


def test_scheduled_cloud_evolution_runs_every_six_hours_in_dry_run():
    workflow = Path(".github/workflows/cloud-evolution.yml").read_text(encoding="utf-8")
    assert 'cron: "23 */6 * * *"' in workflow
    assert "EVOLUTION_DRY_RUN: ${{ github.event_name == 'schedule' || inputs.enable_model_calls != true }}" in workflow


def test_central_scheduler_calls_reusable_planner_and_worker_and_health_pulse():
    scheduler = Path(".github/workflows/cloud-control-plane-scheduler.yml").read_text(encoding="utf-8")
    planner = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    worker = Path(".github/workflows/free-model-cloud-worker.yml").read_text(encoding="utf-8")
    pulse = Path(".github/workflows/geolink-cloud-pulse.yml").read_text(encoding="utf-8")
    assert 'cron: "2-57/5 * * * *"' in scheduler
    assert "ops/central-scheduler-kickoff.txt" in scheduler
    assert "uses: ./.github/workflows/cloud-planner-session.yml" in scheduler
    assert "uses: ./.github/workflows/free-model-cloud-worker.yml" in scheduler
    assert "needs: planner" in scheduler
    assert 'max_tasks: "1"' in scheduler
    assert 'max_runtime_seconds: "120"' in scheduler
    assert "workflow_call:" in planner
    assert "workflow_call:" in worker
    supervisor = Path(".github/workflows/executive-supervisor.yml").read_text(encoding="utf-8")
    assert "ops/central-scheduler-kickoff.txt" in supervisor
    assert 'workflows: ["GeoLink Cloud Control Plane Scheduler"]' in pulse
    assert "scheduled-cloud-health:" in pulse
