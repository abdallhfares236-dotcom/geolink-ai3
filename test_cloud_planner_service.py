import pytest

from cloud_planner_service import build_goal_steps, encode_goal


def test_cloud_planner_builds_stable_sequential_task_dag():
    encoded = encode_goal(
        "goal_cloud_01",
        "Prepare and verify a technical report",
        ["Collect source material", "Analyze the material", "Write and verify the report"],
    )
    first = build_goal_steps(encoded, {"revision": 1})
    retry = build_goal_steps(encoded, {
        "revision": 2,
        "verified_completed_step_ids": ["step_01"],
        "replan_reason": "worker retry",
    })

    assert [step.step_id for step in first] == ["step_01", "step_02", "step_03"]
    assert [step.depends_on for step in first] == [(), ("step_01",), ("step_02",)]
    assert first[0].payload == retry[0].payload
    assert first[1].payload == retry[1].payload
    assert first[0].payload["task_request"]["preferred_provider"] == "mock"
    assert first[0].task_type == "ai.task"


def test_cloud_planner_defaults_to_one_task_when_no_steps_are_supplied():
    encoded = encode_goal("goal_cloud_02", "Do one bounded task", ["Do one bounded task"])
    plan = build_goal_steps(encoded, {"revision": 1})
    assert len(plan) == 1
    assert plan[0].depends_on == ()


def test_cloud_planner_rejects_empty_or_excessive_steps():
    with pytest.raises(ValueError, match="1-20"):
        encode_goal("goal_cloud_03", "A goal", [])
    with pytest.raises(ValueError, match="1-20"):
        encode_goal("goal_cloud_03", "A goal", ["step"] * 21)


def test_cloud_planner_rejects_oversized_step():
    with pytest.raises(ValueError, match="1-1000"):
        encode_goal("goal_cloud_04", "A goal", ["y" * 2000])


def test_cloud_planner_rejects_oversized_persisted_goal():
    with pytest.raises(ValueError, match="limit"):
        encode_goal("goal_cloud_05", "x" * 2000, ["y" * 1000, "z" * 1000])
