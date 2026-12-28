from pathlib import Path

import yaml


def test_worker_presence_schema_is_verified_even_when_queue_is_idle():
    workflow = yaml.safe_load(
        Path(".github/workflows/free-model-cloud-worker.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["free-model-worker"]["steps"]
    presence = next(step for step in steps if step["name"] == "Verify durable worker presence schema")
    assert presence["if"] == "steps.config.outputs.configured == 'true'"
    assert "steps.queue.outputs.has_work" not in presence["if"]


def test_opted_in_portable_skill_schema_is_verified_even_when_queue_is_idle():
    workflow = yaml.safe_load(
        Path(".github/workflows/free-model-cloud-worker.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["free-model-worker"]["steps"]
    portable = next(
        step for step in steps
        if step["name"] == "Verify portable skill context schemas when explicitly enabled"
    )
    assert "steps.config.outputs.configured == 'true'" in portable["if"]
    assert "vars.GEOLINK_ENABLE_PORTABLE_SKILL_CONTEXT == 'true'" in portable["if"]
    assert "steps.queue.outputs.has_work" not in portable["if"]
