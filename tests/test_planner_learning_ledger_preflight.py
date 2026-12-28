from pathlib import Path

import yaml


def test_planner_detects_durable_learning_ledger_and_enables_persistence_when_present():
    workflow = yaml.safe_load(
        Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["bounded-planner"]["steps"]
    probe = next(
        step for step in steps
        if step["name"] == "Detect durable institutional learning ledger schema"
    )
    assert probe["id"] == "learning-ledger"
    assert probe["if"] == "steps.config.outputs.configured == 'true'"
    assert "to_regclass('geolink_institutional_learning_cycles')" in probe["run"]
    assert 'output.write("enabled="' in probe["run"]

    planner = next(step for step in steps if step["name"] == "Process one bounded planner cycle")
    assert planner["env"]["GEOLINK_ENABLE_INSTITUTIONAL_LEARNING_LEDGER"] == "${{ steps.learning-ledger.outputs.enabled }}"

    summary = next(step for step in steps if step["name"] == "Publish planner cycle summary")
    assert summary["env"]["PLANNER_LEARNING_LEDGER_ENABLED"] == "${{ steps.learning-ledger.outputs.enabled }}"
    assert "Durable institutional learning ledger" in summary["run"]


def test_learning_ledger_probe_is_read_only_and_does_not_apply_ddl():
    workflow = yaml.safe_load(
        Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["bounded-planner"]["steps"]
    probe = next(
        step for step in steps
        if step["name"] == "Detect durable institutional learning ledger schema"
    )
    assert "CREATE TABLE" not in probe["run"].upper()
    assert "ALTER TABLE" not in probe["run"].upper()
