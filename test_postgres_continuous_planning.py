"""PostgreSQL integration coverage for the shared continuous planning engine."""
import os
import time
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from agent_team_manager import AgentTeamManager, TeamDefinition, TeamPlanStep
from postgres_continuous_planning import PostgreSQLContinuousPlanningEngine
from postgres_institutional_state import (
    InstitutionalStateConflict,
    PostgreSQLInstitutionalStateStore,
)
from planning_store import PlanningStore, require_planning_store
from postgres_task_queue import PostgreSQLTaskQueue
from worker_runtime import WorkerDefinition, WorkerRegistry


@pytest.fixture
def postgres_runtime():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_plan_" + uuid.uuid4().hex[:12]
    parsed = make_url(url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    admin = create_engine(parsed, future=True)
    with admin.begin() as conn:
        conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query).render_as_string(hide_password=False)

    store = PostgreSQLInstitutionalStateStore(scoped_url)
    queue = PostgreSQLTaskQueue(scoped_url)
    workers = WorkerRegistry()
    workers.register(
        WorkerDefinition(
            worker_id="worker_a",
            name="Worker A",
            role="general",
            task_types=("work.task",),
            model_provider="mock",
        ),
        lambda payload, context: {"ok": True},
    )
    manager = AgentTeamManager(workers, queue)
    manager.register_team(TeamDefinition("core_team", "Core team", ("worker_a",)))
    planner = PostgreSQLContinuousPlanningEngine(
        manager, store, scheduler_name="planner-test", owner_id="planner-host"
    )
    try:
        yield queue, store, planner
    finally:
        queue.close()
        store.close()
        with admin.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        admin.dispose()


def _builder(objective, context):
    return (
        TeamPlanStep("step_a", "worker_a", "work.task", {"objective": objective}),
        TeamPlanStep(
            "step_b",
            "worker_a",
            "work.task",
            {"objective": objective, "phase": 2},
            depends_on=("step_a",),
        ),
    )


def test_postgres_planner_persists_goal_jobs_and_events(postgres_runtime):
    queue, store, planner = postgres_runtime
    state = planner.create_goal(
        "goal_alpha", "Build a durable service", "core_team", _builder
    )
    assert state["status"] == "queued"
    assert [step["status"] for step in state["steps"]] == ["queued", "waiting"]
    assert len(queue.list_jobs()) == 1
    assert len(store.get_plan_jobs("goal_alpha", 1)) == 1
    assert store.get_goal("goal_alpha")["plan_json"]["run_id"] == "goal_alpha-r1"
    assert store.list_events("goal_alpha")[0]["event_type"] in {
        "goal_created", "plan_refreshed"
    }


def test_postgres_planner_unlocks_dependents_from_queue_completion(postgres_runtime):
    queue, _, planner = postgres_runtime
    planner.create_goal("goal_alpha", "Build a durable service", "core_team", _builder)
    job = queue.claim_next("worker-host-1", task_types=("work.task",))
    assert job is not None
    queue.complete(
        job["id"], "worker-host-1", {"verified": True},
        lease_token=job["lease_token"],
    )
    state = planner.dispatch_ready("goal_alpha")
    assert [step["status"] for step in state["steps"]] == ["completed", "queued"]
    assert len(queue.list_jobs()) == 2


def test_postgres_replan_atomically_carries_verified_completions(postgres_runtime):
    queue, store, planner = postgres_runtime
    planner.create_goal("goal_alpha", "Build a durable service", "core_team", _builder)
    first = queue.claim_next("worker-host-1", task_types=("work.task",))
    queue.complete(
        first["id"], "worker-host-1", {"verified": True},
        lease_token=first["lease_token"],
    )
    planner.dispatch_ready("goal_alpha")
    second = queue.claim_next("worker-host-1", task_types=("work.task",))
    queue.fail(
        second["id"], "worker-host-1", "permanent failure",
        retryable=False, lease_token=second["lease_token"],
    )

    def revised_builder(objective, context):
        assert context["verified_completed_step_ids"] == ["step_a"]
        return (
            TeamPlanStep("step_a", "worker_a", "work.task", {"objective": objective}),
            TeamPlanStep(
                "step_b", "worker_a", "work.task",
                {"objective": objective, "revised": True},
                depends_on=("step_a",),
            ),
        )

    state = planner.advance("goal_alpha", revised_builder)
    assert state["revision"] == 2
    assert state["status"] == "queued"
    assert [step["status"] for step in state["steps"]] == ["completed", "queued"]
    assert store.get_completed_steps("goal_alpha", 2) == ["step_a"]
    assert len(store.get_plan_jobs("goal_alpha", 2)) == 1
    assert len(queue.list_jobs()) == 3


def test_stale_planner_generation_cannot_record_step_job_mapping(postgres_runtime):
    _, store, _ = postgres_runtime
    store.create_goal(
        goal_id="goal_alpha",
        objective="Test stale writer",
        team_id="core_team",
        run_id="goal_alpha-r1",
        plan={
            "team_id": "core_team",
            "run_id": "goal_alpha-r1",
            "steps": [{"step_id": "step_a"}],
        },
        event_id="goal-alpha-created",
    )
    old = store.acquire_scheduler_lease(
        scheduler_name="stale-test", owner_id="old-host", lease_seconds=1
    )
    assert old is not None
    time.sleep(1.1)
    new = store.acquire_scheduler_lease(
        scheduler_name="stale-test", owner_id="new-host", lease_seconds=30
    )
    assert new is not None
    assert new["fencing_generation"] == old["fencing_generation"] + 1
    with pytest.raises(InstitutionalStateConflict, match="lease is missing or stale"):
        store.record_plan_jobs(
            goal_id="goal_alpha",
            revision=1,
            jobs=[{"step_id": "step_a", "job_id": "job-stale"}],
            scheduler_name="stale-test",
            scheduler_owner_id="old-host",
            fencing_generation=old["fencing_generation"],
        )
    assert store.get_plan_jobs("goal_alpha", 1) == []


def test_postgres_planner_enforces_the_existing_max_parallel_limit(postgres_runtime):
    queue, _, planner = postgres_runtime

    def wide_builder(objective, context):
        return tuple(
            TeamPlanStep(
                f"step_{letter}", "worker_a", "work.task",
                {"objective": objective, "index": index},
            )
            for index, letter in enumerate(("a", "b", "c", "d", "e"))
        )

    state = planner.create_goal(
        "goal_wide", "Run independent work", "core_team", wide_builder
    )
    assert sum(step["status"] == "queued" for step in state["steps"]) == 4
    assert sum(step["status"] == "pending" for step in state["steps"]) == 1
    assert len(queue.list_jobs()) == 4


def test_postgres_state_store_satisfies_the_expanded_planning_contract(postgres_runtime):
    _, store, _ = postgres_runtime
    assert isinstance(store, PlanningStore)
    assert require_planning_store(store) is store

def test_record_plan_dispatch_commits_mapping_status_and_event_atomically(postgres_runtime):
    _, store, _ = postgres_runtime
    store.create_goal(
        goal_id="goal_atomic", objective="Atomic dispatch", team_id="core_team",
        run_id="goal_atomic-r1",
        plan={"team_id": "core_team", "run_id": "goal_atomic-r1",
              "steps": [{"step_id": "step_a"}]},
        event_id="goal-atomic-created",
    )
    lease = store.acquire_scheduler_lease(
        scheduler_name="atomic-test", owner_id="planner-host", lease_seconds=30,
    )
    assert lease is not None
    store.record_plan_dispatch(
        goal_id="goal_atomic", revision=1,
        jobs=[{"step_id": "step_a", "job_id": "job-atomic"}],
        status="queued", event_id="atomic-dispatch-event",
        details={"enqueued_count": 1, "status": "queued"},
        scheduler_name="atomic-test", scheduler_owner_id="planner-host",
        fencing_generation=lease["fencing_generation"],
    )
    assert store.get_plan_jobs("goal_atomic", 1) == [
        {"step_id": "step_a", "job_id": "job-atomic"}
    ]
    assert store.get_goal("goal_atomic")["status"] == "queued"
    events = store.list_events("goal_atomic")
    assert any(event["event_id"] == "atomic-dispatch-event" for event in events)


def test_record_plan_dispatch_rolls_back_every_write_when_event_conflicts(postgres_runtime):
    _, store, _ = postgres_runtime
    store.create_goal(
        goal_id="goal_rollback", objective="Rollback dispatch", team_id="core_team",
        run_id="goal_rollback-r1",
        plan={"team_id": "core_team", "run_id": "goal_rollback-r1",
              "steps": [{"step_id": "step_a"}]},
        event_id="goal-rollback-created",
    )
    store.append_event(
        event_id="dispatch-conflict", goal_id="goal_rollback", revision=1,
        event_type="preexisting_event", details={"source": "test"},
    )
    lease = store.acquire_scheduler_lease(
        scheduler_name="rollback-test", owner_id="planner-host", lease_seconds=30,
    )
    assert lease is not None
    with pytest.raises(InstitutionalStateConflict, match="event_id was reused"):
        store.record_plan_dispatch(
            goal_id="goal_rollback", revision=1,
            jobs=[{"step_id": "step_a", "job_id": "job-should-rollback"}],
            status="queued", event_id="dispatch-conflict",
            details={"enqueued_count": 1, "status": "queued"},
            scheduler_name="rollback-test", scheduler_owner_id="planner-host",
            fencing_generation=lease["fencing_generation"],
        )
    assert store.get_plan_jobs("goal_rollback", 1) == []
    assert store.get_goal("goal_rollback")["status"] == "pending"
