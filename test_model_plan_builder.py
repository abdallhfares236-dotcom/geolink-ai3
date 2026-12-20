import json

import pytest

from continuous_planning import PlanningError
from model_plan_builder import ModelPlanBuilder


def test_model_plan_builder_parses_strict_plan_json():
    payload = {
        "steps": [
            {"step_id": "research", "worker_id": "research-worker",
             "task_type": "research.web", "payload": {"objective": "Research"},
             "depends_on": []},
            {"step_id": "review", "worker_id": "review-worker",
             "task_type": "review.output", "payload": {"objective": "Review"},
             "depends_on": ["research"]},
        ]
    }
    builder = ModelPlanBuilder(lambda objective, context: json.dumps(payload))
    steps = builder("Prepare a report", {"revision": 1})
    assert [step.step_id for step in steps] == ["research", "review"]
    assert steps[1].depends_on == ("research",)


def test_model_plan_builder_accepts_governed_task_result_shape():
    raw = json.dumps([{
        "step_id": "research", "worker_id": "research-worker",
        "task_type": "research.web", "payload": {"objective": "Research"},
        "depends_on": [],
    }])
    builder = ModelPlanBuilder(lambda objective, context: {
        "status": "completed", "summary": raw,
    })
    assert builder("Prepare a report", {})[0].step_id == "research"


@pytest.mark.parametrize("response", [
    "not json",
    {"status": "failed", "summary": "[]"},
    '[{"step_id":"a","worker_id":"w","task_type":"x","payload":{},"depends_on":[],"admin":true}]',
    '[{"step_id":"a","worker_id":"w","task_type":"x","payload":{},"depends_on":"a"}]',
    "[]",
])
def test_model_plan_builder_rejects_malformed_or_untrusted_shapes(response):
    builder = ModelPlanBuilder(lambda objective, context: response)
    with pytest.raises(PlanningError):
        builder("Prepare a report", {})
