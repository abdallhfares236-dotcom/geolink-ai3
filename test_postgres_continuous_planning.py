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


def test_postgres_planner_publishes_dispatch_to_transactional_outbox(postgres_runtime):
    queue, store, planner = postgres_runtime
    state = planner.create_goal(
        "goal_outbox", "Dispatch through durable metadata", "core_team", _builder
    )
    assert state["status"] == "queued"
    events = store.list_events("goal_outbox")
    dispatch_events = [event for event in events if event["event_type"] == "plan_dispatch_recorded"]
    assert len(dispatch_events) == 1
    outbox = store.claim_outbox(owner_id="planner-outbox-check", limit=10)
    dispatch = [item for item in outbox if item["aggregate_id"] == "goal_outbox"]
    assert len(dispatch) == 1
    assert dispatch[0]["event_id"] == dispatch_events[0]["event_id"]
    assert dispatch[0]["payload_json"]["status"] == "queued"
    assert len(queue.list_jobs()) == 1


def test_postgres_planner_recovers_queue_enqueue_when_metadata_commit_rolls_back(
    postgres_runtime, monkeypatch,
):
    queue, store, planner = postgres_runtime
    original = PostgreSQLInstitutionalStateStore._insert_outbox

    def fail_once(*args, **kwargs):
        monkeypatch.setattr(
            PostgreSQLInstitutionalStateStore, "_insert_outbox",
            staticmethod(original),
        )
        raise RuntimeError("simulated outbox outage")

    monkeypatch.setattr(
        PostgreSQLInstitutionalStateStore, "_insert_outbox", staticmethod(fail_once)
    )
    with pytest.raises(RuntimeError, match="simulated outbox outage"):
        planner.create_goal(
            "goal_recovery", "Recover idempotently after metadata rollback",
            "core_team", _builder,
        )

    # The queue write happened before the metadata transaction and survives it.
    assert len(queue.list_jobs()) == 1
    assert store.get_plan_jobs("goal_recovery", 1) == []
    assert store.get_goal("goal_recovery")["status"] == "pending"
    assert store.claim_outbox(owner_id="dispatcher", limit=10) == []

    # A retry reuses the deterministic queue idempotency key, then commits metadata.
    state = planner.dispatch_ready("goal_recovery")
    assert state["status"] == "queued"
    assert len(queue.list_jobs()) == 1
    assert len(store.get_plan_jobs("goal_recovery", 1)) == 1
    assert store.get_goal("goal_recovery")["status"] == "queued"
    claimed = store.claim_outbox(owner_id="dispatcher", limit=10)
    assert len(claimed) == 1
    assert claimed[0]["payload_json"]["goal_id"] == "goal_recovery"

def test_postgres_dispatch_rejects_stale_scheduler_generation_without_partial_writes(
    postgres_runtime,
):
    _, store, _ = postgres_runtime
    store.create_goal(
        goal_id="goal_fenced_dispatch",
        objective="Verify dispatch fencing is transactionally enforced",
        team_id="core_team",
        run_id="goal_fenced_dispatch-r1",
        plan={
            "team_id": "core_team",
            "run_id": "goal_fenced_dispatch-r1",
            "steps": [{"step_id": "step_a"}],
        },
        event_id="goal-fenced-dispatch-created",
    )

    old = store.acquire_scheduler_lease(
        scheduler_name="dispatch-fencing-test",
        owner_id="old-planner",
        lease_seconds=1,
    )
    assert old is not None
    time.sleep(1.1)
    current = store.acquire_scheduler_lease(
        scheduler_name="dispatch-fencing-test",
        owner_id="current-planner",
        lease_seconds=30,
    )
    assert current is not None
    assert current["fencing_generation"] == old["fencing_generation"] + 1

    with pytest.raises(InstitutionalStateConflict, match="lease is missing or stale"):
        store.record_plan_dispatch(
            goal_id="goal_fenced_dispatch",
            revision=1,
            jobs=[{"step_id": "step_a", "job_id": "stale-job"}],
            status="queued",
            event_id="stale-dispatch-event",
            details={"status": "queued"},
            scheduler_name="dispatch-fencing-test",
            scheduler_owner_id="old-planner",
            fencing_generation=old["fencing_generation"],
        )

    # The rejected stale write must leave no step mapping, event, or outbox row.
    assert store.get_plan_jobs("goal_fenced_dispatch", 1) == []
    assert [event["event_type"] for event in store.list_events("goal_fenced_dispatch")] == [
        "goal_created"
    ]
    assert store.claim_outbox(owner_id="outbox-inspector", limit=10) == []

    # The current fenced owner can publish the same dispatch atomically.
    store.record_plan_dispatch(
        goal_id="goal_fenced_dispatch",
        revision=1,
        jobs=[{"step_id": "step_a", "job_id": "current-job"}],
        status="queued",
        event_id="current-dispatch-event",
        details={"status": "queued"},
        scheduler_name="dispatch-fencing-test",
        scheduler_owner_id="current-planner",
        fencing_generation=current["fencing_generation"],
    )
    assert store.get_plan_jobs("goal_fenced_dispatch", 1) == [
        {"step_id": "step_a", "job_id": "current-job"}
    ]
    assert [event["event_type"] for event in store.list_events("goal_fenced_dispatch")].count(
        "plan_dispatch_recorded"
    ) == 1
    claimed = store.claim_outbox(owner_id="outbox-inspector", limit=10)
    assert len(claimed) == 1
    assert claimed[0]["event_id"] == "current-dispatch-event"
