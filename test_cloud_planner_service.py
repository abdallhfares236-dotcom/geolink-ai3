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


@pytest.mark.skipif(
    not __import__("os").getenv("GEOLINK_TEST_POSTGRES_URL"),
    reason="GEOLINK_TEST_POSTGRES_URL is not configured",
)
def test_postgres_cloud_planner_dispatches_and_advances_a_multistep_goal(monkeypatch):
    import os
    import uuid

    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    from cloud_planner_service import build_runtime
    from planning_service import PlanningService

    parsed = make_url(os.environ["GEOLINK_TEST_POSTGRES_URL"])
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    schema = "geolink_cloud_planner_" + uuid.uuid4().hex[:12]
    admin = create_engine(parsed, future=True)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query).render_as_string(hide_password=False)
    monkeypatch.setenv("GEOLINK_DATABASE_URL", scoped_url)
    queue = engine = None
    try:
        queue, engine = build_runtime()
        goal_id = "goal_cloud_integration"
        encoded = encode_goal(
            goal_id, "Create a verified multi-step deliverable",
            ["Prepare the source summary", "Check and finalize the deliverable"],
        )
        created = engine.create_goal(goal_id, encoded, "cloud_team", build_goal_steps)
        assert created["status"] == "queued"
        assert created["steps"][0]["status"] == "queued"
        first = queue.claim_next("integration-worker-a", task_types=("ai.task",))
        assert first is not None
        queue.complete(first["id"], "integration-worker-a", {"summary": "first complete"},
                       lease_token=first["lease_token"])

        planner = PlanningService(engine, build_goal_steps, interval_seconds=1)
        first_cycle = planner.run_forever(max_cycles=1)
        assert first_cycle["errors"] == 0
        advanced = engine.get_goal(goal_id)
        assert advanced["steps"][0]["status"] == "completed"
        assert advanced["steps"][1]["status"] == "queued"

        second = queue.claim_next("integration-worker-b", task_types=("ai.task",))
        assert second is not None
        queue.complete(second["id"], "integration-worker-b", {"summary": "second complete"},
                       lease_token=second["lease_token"])
        second_cycle = planner.run_forever(max_cycles=1)
        assert second_cycle["errors"] == 0
        assert engine.get_goal(goal_id)["status"] == "completed"
        planner.close()
    finally:
        if engine is not None:
            engine.close()
        if queue is not None:
            queue.close()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()
