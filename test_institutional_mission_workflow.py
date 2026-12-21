from pathlib import Path


def test_institutional_mission_workflow_is_six_hour_opt_in_and_main_only():
    workflow = Path(".github/workflows/institutional-autonomous-mission.yml").read_text(encoding="utf-8")
    assert 'cron: "7 */6 * * *"' in workflow
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "vars.GEOLINK_ENABLE_CLOUD_PLANNER" in workflow
    assert "secrets.GEOLINK_DATABASE_URL" in workflow
    assert "python -m scripts.submit_institutional_mission" in workflow


def test_mission_intake_is_durable_and_not_an_agent_execution_bypass():
    source = Path("scripts/submit_institutional_mission.py").read_text(encoding="utf-8")
    assert '"planner.goal.request"' in source
    assert 'idempotency_key=f"institutional-mission:{mission_id}"' in source
    assert "PostgreSQLTaskQueue" in source
    assert "OPENAI_API_KEY" not in source
    assert "GEMINI_API_KEY" not in source
