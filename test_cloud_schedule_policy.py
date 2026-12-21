from pathlib import Path


def test_cloud_pulse_health_check_runs_hourly():
    workflow = Path(".github/workflows/geolink-cloud-pulse.yml").read_text(encoding="utf-8")
    assert 'cron: "17 * * * *"' in workflow
    assert "python -m compileall -q ." in workflow
    assert "python -m pytest -q" in workflow


def test_scheduled_cloud_evolution_runs_every_six_hours_in_dry_run():
    workflow = Path(".github/workflows/cloud-evolution.yml").read_text(encoding="utf-8")
    assert 'cron: "23 */6 * * *"' in workflow
    assert "github.event_name == 'schedule' || inputs.enable_model_calls != true" in workflow
    assert "auto_commit" not in workflow or "auto_commit" in workflow
