"""Integration tests run only against a dedicated disposable PostgreSQL database."""
import os
import threading
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from postgres_task_queue import PostgreSQLTaskQueue
from task_queue import LeaseError, TaskQueueError


@pytest.fixture
def pg_queue():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_test_" + uuid.uuid4().hex[:12]
    parsed = make_url(url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    admin = create_engine(parsed, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query)
    queue = PostgreSQLTaskQueue(scoped_url.render_as_string(hide_password=False))
    try:
        yield queue
    finally:
        queue.engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_postgres_idempotency_and_conflicting_replay(pg_queue):
    first = pg_queue.enqueue("work.task", {"v": 1}, idempotency_key="same-key")
    replay = pg_queue.enqueue("work.task", {"v": 1}, idempotency_key="same-key")
    assert first["created"] is True
    assert replay["created"] is False
    assert replay["job"]["id"] == first["job"]["id"]
    with pytest.raises(TaskQueueError):
        pg_queue.enqueue("work.task", {"v": 2}, idempotency_key="same-key")


def test_postgres_claim_fencing_and_completion(pg_queue):
    job = pg_queue.enqueue("work.task", {"v": 1})["job"]
    claim = pg_queue.claim_next("host-a", lease_seconds=30)
    assert claim["id"] == job["id"]
    assert pg_queue.heartbeat(job["id"], "host-a", lease_token=claim["lease_token"])
    with pytest.raises(LeaseError):
        pg_queue.complete(job["id"], "host-b", {}, lease_token=claim["lease_token"])
    done = pg_queue.complete(job["id"], "host-a", {"ok": True},
                             lease_token=claim["lease_token"])
    assert done["status"] == "completed"


def test_postgres_skip_locked_claims_distinct_jobs_concurrently(pg_queue):
    for index in range(8):
        pg_queue.enqueue("work.task", {"index": index})
    claimed = []
    lock = threading.Lock()

    def worker(index):
        job = pg_queue.claim_next(f"host-{index}", lease_seconds=60)
        if job:
            with lock:
                claimed.append(job["id"])

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(claimed) == 8
    assert len(set(claimed)) == 8


def test_postgres_queue_is_accepted_by_worker_dispatcher(pg_queue):
    from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry

    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition("pg-worker", "PostgreSQL worker", "general", ("work.task",), (), "mock"),
        lambda payload, context: {"echo": payload["value"]},
    )
    created = pg_queue.enqueue("work.task", {"value": "shared queue"})
    result = WorkerDispatcher(pg_queue, registry).dispatch_once("worker-host")
    assert result["status"] == "completed"
    assert result["job"]["id"] == created["job"]["id"]
    assert result["job"]["result"] == {"echo": "shared queue"}


def test_continuous_planner_accepts_postgres_queue_backend(pg_queue, tmp_path):
    from agent_team_manager import AgentTeamManager, TeamDefinition, TeamPlanStep
    from continuous_planning import ContinuousPlanningEngine
    from worker_runtime import WorkerDefinition, WorkerRegistry

    workers = WorkerRegistry()
    workers.register(
        WorkerDefinition("planner-worker", "Planner worker", "planner", ("plan.step",), (), "mock"),
        lambda payload, context: {"ok": True},
    )
    manager = AgentTeamManager(workers, pg_queue)
    manager.register_team(TeamDefinition("planner_team", "Planner team", ("planner-worker",)))
    engine = ContinuousPlanningEngine(manager, str(tmp_path / "plan-metadata.sqlite3"))

    def builder(objective, context):
        return (TeamPlanStep("root_step", "planner-worker", "plan.step", {"objective": objective}),)

    state = engine.create_goal("goal_postgres", "Coordinate shared workers", "planner_team", builder)
    assert state["status"] == "queued"
    assert len(pg_queue.list_jobs()) == 1


def test_postgres_expired_lease_is_reclaimed_with_new_fencing_token(pg_queue):
    import time

    job = pg_queue.enqueue("work.task", {"value": 1})["job"]
    stale = pg_queue.claim_next("host-old", lease_seconds=1)
    time.sleep(1.1)
    fresh = pg_queue.claim_next("host-new", lease_seconds=30)
    assert fresh["id"] == job["id"]
    assert fresh["lease_token"] != stale["lease_token"]
    with pytest.raises(LeaseError):
        pg_queue.complete(job["id"], "host-old", {"stale": True},
                          lease_token=stale["lease_token"])
    assert pg_queue.complete(job["id"], "host-new", {"fresh": True},
                              lease_token=fresh["lease_token"])["status"] == "completed"


def test_postgres_idempotency_lookup_supports_handoff_reconciliation(pg_queue):
    created = pg_queue.enqueue(
        "handoff.task", {"correlation_id": "corr-lookup"},
        idempotency_key="handoff:lookup-key",
    )
    found = pg_queue.get_by_idempotency_key("handoff:lookup-key")
    assert found is not None
    assert found["id"] == created["job"]["id"]
    assert found["payload"]["correlation_id"] == "corr-lookup"
    assert pg_queue.get_by_idempotency_key("handoff:missing") is None



def test_postgres_queue_preserves_explicit_model_name_across_retry(pg_queue):
    from ai_task_protocol import TaskRequest, validate_task_request

    request = TaskRequest(
        task_id="pg-model-retry", task_type="work.task",
        objective="Retain model selection through worker recovery",
        preferred_provider="mock", model_name="local-code-model-v3",
    )
    created = pg_queue.enqueue(
        "work.task", {"task_request": request.to_dict()},
        idempotency_key="pg-model-retry", max_attempts=3,
    )
    first = pg_queue.claim_next("host-first", task_types=("work.task",))
    assert first["id"] == created["job"]["id"]
    assert validate_task_request(first["payload"]["task_request"]).model_name == "local-code-model-v3"
    pg_queue.fail(first["id"], "host-first", "simulated retryable interruption",
                  retryable=True, lease_token=first["lease_token"])
    recovered = pg_queue.claim_next("host-recovery", task_types=("work.task",))
    assert recovered is not None
    restored = validate_task_request(recovered["payload"]["task_request"])
    assert restored.model_name == "local-code-model-v3"
    assert restored.preferred_provider == "mock"
    assert recovered["attempts"] == 2
