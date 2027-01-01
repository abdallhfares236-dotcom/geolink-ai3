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
