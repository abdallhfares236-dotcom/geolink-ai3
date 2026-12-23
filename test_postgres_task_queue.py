"""Integration tests run only against a dedicated disposable PostgreSQL database."""
import os
import subprocess
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.engine import make_url

from postgres_task_queue import PostgreSQLTaskQueue
from task_queue import LeaseError, TaskQueueError
from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry
from worker_service import WorkerService


@pytest.fixture
def pg_queue():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_test_" + uuid.uuid4().hex[:12]
    admin = create_engine(url, pool_pre_ping=True, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    parsed = make_url(url)
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query)
    queue = PostgreSQLTaskQueue(scoped_url.render_as_string(hide_password=False))
    try:
        yield queue
    finally:
        queue.engine.dispose()
        # The server-restart regression invalidates pre-restart admin connections too.
        admin.dispose()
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


def test_postgres_claim_fencing_and_expired_lease(pg_queue):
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


def test_postgres_find_by_nested_task_id(pg_queue):
    task_id = "approval-target-" + uuid.uuid4().hex
    queued = pg_queue.enqueue(
        "ai.task",
        {"task_request": {"task_id": task_id, "objective": "approved task"}},
        idempotency_key="team-run-step-" + uuid.uuid4().hex,
    )
    found = pg_queue.get_by_task_id(task_id)
    assert found is not None
    assert found["id"] == queued["job"]["id"]
    assert found["status"] == "queued"
    assert pg_queue.get_by_task_id("not-a-real-task") is None


def test_provider_approval_promotes_only_the_matching_queued_task(pg_queue):
    task_id = "approved-route-" + uuid.uuid4().hex
    queued = pg_queue.enqueue(
        "ai.task",
        {"task_request": {
            "task_id": task_id,
            "task_type": "ai.task",
            "preferred_provider": None,
            "model_name": None,
        }},
        idempotency_key="approved-route-idem-" + uuid.uuid4().hex,
    )
    assert pg_queue.claim_next(
        worker_id="free-worker", lease_seconds=10,
        task_types=("ai.task.approved.openrouter",),
    ) is None

    promoted = pg_queue.promote_task_for_provider_approval(
        task_id, provider="openrouter", model_name="openai/gpt-oss-20b:free"
    )
    assert promoted["id"] == queued["job"]["id"]
    assert promoted["task_type"] == "ai.task.approved.openrouter"
    assert promoted["payload"]["task_request"]["task_type"] == "ai.task.approved.openrouter"

    claimed = pg_queue.claim_next(
        worker_id="free-worker", lease_seconds=10,
        task_types=("ai.task.approved.openrouter",),
    )
    assert claimed is not None
    assert claimed["id"] == queued["job"]["id"]


def test_revoking_approval_demotes_only_a_still_queued_task(pg_queue):
    task_id = "revoke-route-" + uuid.uuid4().hex
    pg_queue.enqueue(
        "ai.task",
        {"task_request": {
            "task_id": task_id,
            "task_type": "ai.task",
            "preferred_provider": "openrouter",
            "model_name": "openai/gpt-oss-20b:free",
        }},
        idempotency_key="revoke-route-idem-" + uuid.uuid4().hex,
    )
    pg_queue.promote_task_for_provider_approval(
        task_id, provider="openrouter", model_name="openai/gpt-oss-20b:free"
    )
    assert pg_queue.revoke_task_for_provider_approval(task_id) is True
    restored = pg_queue.get_by_task_id(task_id)
    assert restored["status"] == "queued"
    assert restored["task_type"] == "ai.task"
    assert restored["payload"]["task_request"]["task_type"] == "ai.task"


def test_provider_approval_preserves_specialist_route_and_revoke_restores_it(pg_queue):
    task_id = "approved-research-" + uuid.uuid4().hex
    queued = pg_queue.enqueue(
        "ai.task.research",
        {"task_request": {
            "task_id": task_id, "task_type": "ai.task.research",
            "preferred_provider": "openrouter", "model_name": None,
        }},
        idempotency_key="approved-research-idem-" + uuid.uuid4().hex,
    )
    promoted = pg_queue.promote_task_for_provider_approval(
        task_id, provider="openrouter", model_name="openai/gpt-oss-20b:free"
    )
    assert promoted["id"] == queued["job"]["id"]
    assert promoted["task_type"] == "ai.task.approved.openrouter.research"
    assert promoted["payload"]["task_request"]["task_type"] == "ai.task.approved.openrouter.research"
    claimed = pg_queue.claim_next(
        "specialist-free-worker", lease_seconds=10,
        task_types=("ai.task.approved.openrouter.research",),
    )
    assert claimed is not None
    assert claimed["task_type"] == "ai.task.approved.openrouter.research"
    pg_queue.fail(claimed["id"], "specialist-free-worker", "test retry", retryable=True,
                  lease_token=claimed["lease_token"])
    # Requeue the task and verify revocation restores the original specialist route.
    pg_queue.revoke_task_for_provider_approval(task_id)
    restored = pg_queue.get_by_task_id(task_id)
    assert restored["task_type"] == "ai.task.research"
    assert restored["payload"]["task_request"]["task_type"] == "ai.task.research"


def test_postgres_expired_lease_reclaim_fences_stale_worker(pg_queue):
    job = pg_queue.enqueue("work.task", {"recovery": "lease-expiry"})["job"]
    first = pg_queue.claim_next("host-a", lease_seconds=30)
    assert first is not None
    assert first["id"] == job["id"]

    # Expire the lease using the database clock, avoiding sleeps and host clock skew.
    with pg_queue.engine.begin() as conn:
        conn.execute(text("""
            UPDATE geolink_jobs
            SET lease_until = EXTRACT(EPOCH FROM clock_timestamp()) - 1
            WHERE id = :id
        """), {"id": job["id"]})

    # An expired owner cannot renew, even before another worker reclaims the task.
    assert pg_queue.heartbeat(
        job["id"], "host-a", lease_token=first["lease_token"]
    ) is False

    second = pg_queue.claim_next("host-b", lease_seconds=30)
    assert second is not None
    assert second["id"] == job["id"]
    assert second["lease_token"] != first["lease_token"]

    # Reclaiming rotates the fencing token; every stale mutation is rejected.
    assert pg_queue.heartbeat(
        job["id"], "host-a", lease_token=first["lease_token"]
    ) is False
    with pytest.raises(LeaseError):
        pg_queue.complete(
            job["id"], "host-a", {"stale": True},
            lease_token=first["lease_token"],
        )
    assert pg_queue.heartbeat(
        job["id"], "host-b", lease_token=second["lease_token"]
    ) is True


def test_postgres_heartbeat_does_not_revive_lease_after_lock_wait(pg_queue):
    job = pg_queue.enqueue("work.task", {"race": "heartbeat-expiry"})["job"]
    claim = pg_queue.claim_next("host-a", lease_seconds=30)
    assert claim is not None

    statement_started = threading.Event()
    heartbeat_result = []
    heartbeat_errors = []
    heartbeat_statement = {"value": False}

    def observe_statement(_conn, _cursor, statement, _parameters, _context, _executemany):
        normalized = " ".join(statement.upper().split())
        if ("WITH LOCKED AS MATERIALIZED" in normalized
                or "UPDATE GEO_LINK_JOBS SET LEASE_UNTIL" in normalized):
            heartbeat_statement["value"] = True
            statement_started.set()

    event.listen(pg_queue.engine, "before_cursor_execute", observe_statement)
    try:
        with pg_queue.engine.connect() as blocker:
            transaction = blocker.begin()
            blocker.execute(text(
                "SELECT id FROM geolink_jobs WHERE id=:id FOR UPDATE"
            ), {"id": job["id"]})
            blocker.execute(text("""
                UPDATE geolink_jobs
                SET lease_until = EXTRACT(EPOCH FROM clock_timestamp()) + 0.4
                WHERE id = :id
            """), {"id": job["id"]})

            def renew():
                try:
                    heartbeat_result.append(pg_queue.heartbeat(
                        job["id"], "host-a", lease_seconds=30,
                        lease_token=claim["lease_token"],
                    ))
                except Exception as exc:  # surfaced in the main test thread
                    heartbeat_errors.append(exc)

            worker = threading.Thread(target=renew)
            worker.start()
            assert statement_started.wait(timeout=5), "heartbeat did not reach its SQL statement"
            # The heartbeat is now blocked behind our row lock. Let its lease expire.
            import time
            time.sleep(0.6)
            transaction.commit()
            worker.join(timeout=5)
            assert not worker.is_alive(), "heartbeat thread did not finish"
        assert not heartbeat_errors
        assert heartbeat_result == [False]
    finally:
        event.remove(pg_queue.engine, "before_cursor_execute", observe_statement)


@pytest.mark.parametrize("operation", ["complete", "fail"])
def test_postgres_terminal_mutation_rejects_lease_expired_during_row_lock_wait(
    pg_queue, operation
):
    job = pg_queue.enqueue("work.task", {"race": operation + "-expiry"})["job"]
    claim = pg_queue.claim_next("host-a", lease_seconds=30)
    assert claim is not None

    statement_started = threading.Event()
    outcomes = []
    errors = []

    def observe_statement(_conn, _cursor, statement, _parameters, _context, _executemany):
        normalized = " ".join(statement.upper().split())
        if "WITH LOCKED AS MATERIALIZED" in normalized and "UPDATE GEOLINK_JOBS AS JOB" in normalized:
            statement_started.set()

    def mutate():
        try:
            if operation == "complete":
                outcomes.append(pg_queue.complete(
                    job["id"], "host-a", {"late": True},
                    lease_token=claim["lease_token"],
                ))
            else:
                outcomes.append(pg_queue.fail(
                    job["id"], "host-a", "late failure",
                    retryable=True, lease_token=claim["lease_token"],
                ))
        except Exception as exc:
            errors.append(exc)

    event.listen(pg_queue.engine, "before_cursor_execute", observe_statement)
    try:
        with pg_queue.engine.connect() as blocker:
            transaction = blocker.begin()
            blocker.execute(text(
                "SELECT id FROM geolink_jobs WHERE id=:id FOR UPDATE"
            ), {"id": job["id"]})
            blocker.execute(text("""
                UPDATE geolink_jobs
                SET lease_until = EXTRACT(EPOCH FROM clock_timestamp()) + 0.4
                WHERE id = :id
            """), {"id": job["id"]})

            worker = threading.Thread(target=mutate)
            worker.start()
            assert statement_started.wait(timeout=5), f"{operation} did not reach its SQL statement"
            # The terminal mutation is blocked on the row lock until its lease expires.
            import time
            time.sleep(0.6)
            transaction.commit()
            worker.join(timeout=5)
            assert not worker.is_alive(), f"{operation} thread did not finish"
        assert outcomes == []
        assert len(errors) == 1
        assert isinstance(errors[0], LeaseError)
        persisted = pg_queue.get(job["id"])
        assert persisted["status"] == "running"
        assert persisted["lease_until"] is not None
    finally:
        event.remove(pg_queue.engine, "before_cursor_execute", observe_statement)


def test_postgres_crash_recovery_reclaims_and_fences_old_owner(pg_queue):
    job = pg_queue.enqueue(
        "work.task", {"recovery": "crashed-worker"}, max_attempts=3
    )["job"]
    first = pg_queue.claim_next("crashed-host", lease_seconds=30)
    assert first is not None and first["id"] == job["id"]

    # Simulate process death: the queue retains the running lease until expiry.
    with pg_queue.engine.begin() as conn:
        conn.execute(text("""
            UPDATE geolink_jobs
            SET lease_until = EXTRACT(EPOCH FROM clock_timestamp()) - 1
            WHERE id = :id
        """), {"id": job["id"]})

    recovered = pg_queue.claim_next("recovery-host", lease_seconds=30)
    assert recovered is not None
    assert recovered["id"] == job["id"]
    assert recovered["attempts"] == 2
    assert recovered["lease_token"] != first["lease_token"]

    with pytest.raises(LeaseError):
        pg_queue.fail(
            job["id"], "crashed-host", "late stale failure",
            retryable=True, lease_token=first["lease_token"],
        )
    with pytest.raises(LeaseError):
        pg_queue.complete(
            job["id"], "crashed-host", {"stale": True},
            lease_token=first["lease_token"],
        )

    completed = pg_queue.complete(
        job["id"], "recovery-host", {"recovered": True},
        lease_token=recovered["lease_token"],
    )
    assert completed["status"] == "completed"
    assert completed["result"] == {"recovered": True}


def test_postgres_retry_limit_terminalizes_expired_job(pg_queue):
    job = pg_queue.enqueue(
        "work.task", {"recovery": "retry-limit"}, max_attempts=2
    )["job"]
    first = pg_queue.claim_next("host-a", lease_seconds=30)
    assert first is not None and first["id"] == job["id"]

    with pg_queue.engine.begin() as conn:
        conn.execute(text("""
            UPDATE geolink_jobs
            SET lease_until = EXTRACT(EPOCH FROM clock_timestamp()) - 1
            WHERE id = :id
        """), {"id": job["id"]})

    second = pg_queue.claim_next("host-b", lease_seconds=30)
    assert second is not None
    assert second["id"] == job["id"]
    assert second["attempts"] == 2
    assert second["lease_token"] != first["lease_token"]

    with pg_queue.engine.begin() as conn:
        conn.execute(text("""
            UPDATE geolink_jobs
            SET lease_until = EXTRACT(EPOCH FROM clock_timestamp()) - 1
            WHERE id = :id
        """), {"id": job["id"]})

    assert pg_queue.claim_next("host-c", lease_seconds=30) is None
    persisted = pg_queue.get(job["id"])
    assert persisted["status"] == "failed"
    assert persisted["attempts"] == 2
    assert persisted["lease_owner"] is None
    assert persisted["lease_until"] is None
    assert persisted["last_error"] == "worker lease expired; retry limit reached"


def test_postgres_worker_dispatch_preflights_lease_and_persists_result(pg_queue, monkeypatch):
    created = pg_queue.enqueue(
        "integration.research", {"goal": "verify PostgreSQL worker execution"}
    )
    heartbeat_calls = []
    original_heartbeat = pg_queue.heartbeat

    def tracked_heartbeat(*args, **kwargs):
        heartbeat_calls.append((args, kwargs))
        return original_heartbeat(*args, **kwargs)

    monkeypatch.setattr(pg_queue, "heartbeat", tracked_heartbeat)
    handler_calls = []
    registry = WorkerRegistry()

    def handler(payload, context):
        assert heartbeat_calls, "trusted handler started before PostgreSQL lease preflight"
        handler_calls.append(payload)
        return {"summary": "completed", "goal": payload["goal"]}

    registry.register(
        WorkerDefinition(
            "postgres-integration-worker", "PostgreSQL integration worker",
            "researcher", ("integration.research",), ("durable-queue",), "mock",
        ),
        handler,
    )

    result = WorkerDispatcher(pg_queue, registry).dispatch_once(
        "postgres-integration-runtime", lease_seconds=30
    )

    assert result["status"] == "completed"
    assert result["job"]["id"] == created["job"]["id"]
    assert result["job"]["result"] == {
        "summary": "completed", "goal": "verify PostgreSQL worker execution"
    }
    assert handler_calls == [{"goal": "verify PostgreSQL worker execution"}]
    persisted = pg_queue.get(created["job"]["id"])
    assert persisted["status"] == "completed"
    assert persisted["result"] == result["job"]["result"]
    assert persisted["lease_owner"] is None
    assert persisted["lease_until"] is None



def test_postgres_worker_does_not_commit_after_lease_lost_inside_handler(pg_queue):
    created = pg_queue.enqueue(
        "integration.research", {"goal": "simulate worker pause and lease expiry"}
    )
    registry = WorkerRegistry()
    stale_lease_tokens = []

    def handler(payload, context):
        # Capture the original fencing token before simulating a paused worker.
        with pg_queue.engine.begin() as connection:
            stale_lease_tokens.append(connection.execute(text(
                "SELECT lease_token FROM geolink_jobs WHERE id = :job_id"
            ), {"job_id": context.job_id}).scalar_one())
            connection.execute(text("""
                UPDATE geolink_jobs
                SET lease_until = EXTRACT(EPOCH FROM clock_timestamp()) - 1
                WHERE id = :job_id
            """), {"job_id": context.job_id})
        context.ensure_lease()
        return {"stale": True}

    registry.register(
        WorkerDefinition(
            "postgres-paused-worker", "PostgreSQL paused worker",
            "researcher", ("integration.research",), ("lease-recovery",), "mock",
        ),
        handler,
    )

    result = WorkerDispatcher(pg_queue, registry).dispatch_once(
        "postgres-paused-runtime", lease_seconds=30
    )

    assert result["status"] == "lease_lost"
    assert result["job_id"] == created["job"]["id"]
    persisted = pg_queue.get(created["job"]["id"])
    assert persisted["status"] == "running"
    assert persisted["result"] is None

    recovered = pg_queue.claim_next("postgres-recovery-runtime", lease_seconds=30)
    assert recovered is not None
    assert recovered["id"] == created["job"]["id"]
    assert len(stale_lease_tokens) == 1
    assert recovered["lease_token"] != stale_lease_tokens[0]
    completed = pg_queue.complete(
        recovered["id"], "postgres-recovery-runtime",
        {"recovered": True}, lease_token=recovered["lease_token"],
    )
    assert completed["status"] == "completed"
    assert completed["result"] == {"recovered": True}



def test_postgres_dispatchers_execute_distinct_jobs_concurrently(pg_queue):
    jobs = [
        pg_queue.enqueue("integration.research", {"index": index})["job"]
        for index in range(2)
    ]
    barrier = threading.Barrier(2)
    executions = []
    execution_lock = threading.Lock()
    registry = WorkerRegistry()

    def handler(payload, context):
        # Hold both workers until both have claimed distinct jobs.
        barrier.wait(timeout=5)
        with execution_lock:
            executions.append((payload["index"], context.runtime_worker_id))
        return {"processed_index": payload["index"]}

    registry.register(
        WorkerDefinition(
            "postgres-concurrent-worker", "PostgreSQL concurrent worker",
            "researcher", ("integration.research",), ("concurrent-dispatch",), "mock",
        ),
        handler,
    )

    def dispatch(worker_index):
        dispatcher = WorkerDispatcher(pg_queue, registry)
        return dispatcher.dispatch_once(
            f"postgres-concurrent-runtime-{worker_index}", lease_seconds=30
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(dispatch, range(2)))

    assert [result["status"] for result in results] == ["completed", "completed"]
    completed_ids = [result["job"]["id"] for result in results]
    assert set(completed_ids) == {job["id"] for job in jobs}
    assert len(set(completed_ids)) == 2
    assert sorted(index for index, _ in executions) == [0, 1]
    assert len({worker_id for _, worker_id in executions}) == 2

    for job in jobs:
        persisted = pg_queue.get(job["id"])
        assert persisted["status"] == "completed"
        assert persisted["result"] == {"processed_index": job["payload"]["index"]}
        assert persisted["lease_owner"] is None
        assert persisted["lease_until"] is None


def test_postgres_worker_service_recovers_expired_job_after_restart(pg_queue):
    created = pg_queue.enqueue(
        "integration.research", {"goal": "recover work after worker process restart"}
    )
    interrupted_claim = pg_queue.claim_next(
        "postgres-runtime-before-restart", lease_seconds=30
    )
    assert interrupted_claim is not None
    assert interrupted_claim["id"] == created["job"]["id"]

    # Simulate the previous process disappearing after claim and its lease expiring.
    with pg_queue.engine.begin() as connection:
        connection.execute(text("""
            UPDATE geolink_jobs
            SET lease_until = EXTRACT(EPOCH FROM clock_timestamp()) - 1
            WHERE id = :job_id
        """), {"job_id": created["job"]["id"]})

    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition(
            "postgres-restart-worker", "PostgreSQL restart recovery worker",
            "researcher", ("integration.research",), ("restart-recovery",), "mock",
        ),
        lambda payload, context: {"recovered_goal": payload["goal"]},
    )
    restarted_service = WorkerService(
        WorkerDispatcher(pg_queue, registry),
        "postgres-runtime-after-restart",
        idle_poll_seconds=0.05,
    )

    stats = restarted_service.run_forever(max_tasks=1, max_runtime_seconds=5)

    assert stats["status"] == "stopped"
    assert stats["stop_reason"] == "max_tasks"
    assert stats["processed_tasks"] == 1
    assert stats["jobs_completed"] == 1
    persisted = pg_queue.get(created["job"]["id"])
    assert persisted["status"] == "completed"
    assert persisted["attempts"] == 2
    assert persisted["result"] == {
        "recovered_goal": "recover work after worker process restart"
    }
    assert persisted["lease_owner"] is None
    assert persisted["lease_until"] is None


def test_postgres_worker_service_polls_executes_and_stops_after_one_task(pg_queue):
    created = pg_queue.enqueue(
        "integration.research", {"goal": "verify durable service polling"}
    )
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition(
            "postgres-service-worker", "PostgreSQL service worker",
            "researcher", ("integration.research",), ("service-polling",), "mock",
        ),
        lambda payload, context: {"processed_goal": payload["goal"]},
    )
    service = WorkerService(
        WorkerDispatcher(pg_queue, registry),
        "postgres-service-runtime",
        idle_poll_seconds=0.05,
    )

    stats = service.run_forever(max_tasks=1, max_runtime_seconds=5)

    assert stats["status"] == "stopped"
    assert stats["stop_reason"] == "max_tasks"
    assert stats["processed_tasks"] == 1
    assert stats["jobs_completed"] == 1
    persisted = pg_queue.get(created["job"]["id"])
    assert persisted["status"] == "completed"
    assert persisted["result"] == {"processed_goal": "verify durable service polling"}



@pytest.mark.parametrize("worker_count", [4, 8])
def test_postgres_worker_fleet_processes_distinct_jobs_without_duplicate_execution(
    pg_queue, worker_count
):
    jobs = [
        pg_queue.enqueue(
            "integration.research", {"index": index, "batch": worker_count}
        )["job"]
        for index in range(worker_count)
    ]
    barrier = threading.Barrier(worker_count)
    executions = []
    execution_lock = threading.Lock()
    registry = WorkerRegistry()

    def handler(payload, context):
        # Force the full worker fleet to overlap after each worker has claimed a job.
        barrier.wait(timeout=15)
        with execution_lock:
            executions.append((payload["index"], context.runtime_worker_id))
        return {"processed_index": payload["index"], "batch": payload["batch"]}

    registry.register(
        WorkerDefinition(
            "postgres-worker-fleet", "PostgreSQL worker fleet",
            "researcher", ("integration.research",), ("fleet-stress",), "mock",
        ),
        handler,
    )

    def dispatch(worker_index):
        return WorkerDispatcher(pg_queue, registry).dispatch_once(
            f"postgres-fleet-runtime-{worker_index}", lease_seconds=60
        )

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        results = list(executor.map(dispatch, range(worker_count)))

    assert len(results) == worker_count
    assert all(result["status"] == "completed" for result in results)
    completed_ids = [result["job"]["id"] for result in results]
    assert len(set(completed_ids)) == worker_count
    assert set(completed_ids) == {job["id"] for job in jobs}

    executed_indexes = [index for index, _ in executions]
    executed_workers = [worker_id for _, worker_id in executions]
    assert sorted(executed_indexes) == list(range(worker_count))
    assert len(executed_indexes) == worker_count
    assert len(set(executed_workers)) == worker_count

    for job in jobs:
        persisted = pg_queue.get(job["id"])
        assert persisted["status"] == "completed"
        assert persisted["result"] == {
            "processed_index": job["payload"]["index"],
            "batch": worker_count,
        }
        assert persisted["lease_owner"] is None
        assert persisted["lease_until"] is None


def test_postgres_worker_service_recovers_after_transient_database_disconnect(
    pg_queue, monkeypatch
):
    created = pg_queue.enqueue(
        "integration.research", {"goal": "resume after transient database disconnect"}
    )
    original_claim_next = pg_queue.claim_next
    attempts = {"count": 0}

    def disconnect_once(*args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            # Drop pooled connections and surface a DBAPI-level socket-reset error.
            pg_queue.engine.dispose()
            raise OperationalError(
                "SELECT claim_next", {}, OSError("simulated PostgreSQL connection reset")
            )
        return original_claim_next(*args, **kwargs)

    monkeypatch.setattr(pg_queue, "claim_next", disconnect_once)
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition(
            "postgres-reconnect-worker", "PostgreSQL reconnect worker",
            "researcher", ("integration.research",), ("db-reconnect",), "mock",
        ),
        lambda payload, context: {"resumed_goal": payload["goal"]},
    )
    service = WorkerService(
        WorkerDispatcher(pg_queue, registry),
        "postgres-reconnect-runtime",
        idle_poll_seconds=0.01,
        initial_error_backoff_seconds=0.01,
        max_error_backoff_seconds=0.05,
    )

    stats = service.run_forever(max_tasks=1, max_runtime_seconds=5)

    assert attempts["count"] >= 2
    assert stats["status"] == "stopped"
    assert stats["stop_reason"] == "max_tasks"
    assert stats["dispatch_errors"] == 1
    assert stats["last_error_type"] == "OperationalError"
    assert stats["jobs_completed"] == 1
    persisted = pg_queue.get(created["job"]["id"])
    assert persisted["status"] == "completed"
    assert persisted["attempts"] == 1
    assert persisted["result"] == {
        "resumed_goal": "resume after transient database disconnect"
    }
    assert persisted["lease_owner"] is None
    assert persisted["lease_until"] is None
    service.close()


def test_postgres_worker_service_reconnects_after_backend_connection_termination(
    pg_queue
):
    created = pg_queue.enqueue(
        "integration.research", {"goal": "resume after terminated PostgreSQL backend"}
    )
    admin_engine = create_engine(pg_queue.engine.url, future=True)
    terminated = {"count": 0}

    def terminate_worker_backend_once(
        connection, _cursor, statement, _parameters, _context, _executemany
    ):
        if terminated["count"] or not statement.lstrip().startswith(
            "SELECT EXTRACT(EPOCH FROM clock_timestamp())"
        ):
            return
        dbapi_connection = connection.connection.driver_connection
        probe = dbapi_connection.cursor()
        try:
            probe.execute("SELECT pg_backend_pid()")
            backend_pid = probe.fetchone()[0]
        finally:
            probe.close()
        with admin_engine.begin() as admin:
            killed = admin.execute(
                text("SELECT pg_terminate_backend(:pid)"), {"pid": backend_pid}
            ).scalar_one()
        assert killed is True
        terminated["count"] += 1

    event.listen(pg_queue.engine, "before_cursor_execute", terminate_worker_backend_once)
    registry = WorkerRegistry()
    handler_calls = []
    registry.register(
        WorkerDefinition(
            "postgres-backend-recovery-worker", "PostgreSQL backend recovery worker",
            "researcher", ("integration.research",), ("backend-reconnect",), "mock",
        ),
        lambda payload, context: (
            handler_calls.append(payload["goal"])
            or {"resumed_goal": payload["goal"]}
        ),
    )
    service = WorkerService(
        WorkerDispatcher(pg_queue, registry),
        "postgres-backend-recovery-runtime",
        idle_poll_seconds=0.01,
        initial_error_backoff_seconds=0.01,
        max_error_backoff_seconds=0.05,
    )

    try:
        stats = service.run_forever(max_tasks=1, max_runtime_seconds=5)
    finally:
        event.remove(pg_queue.engine, "before_cursor_execute", terminate_worker_backend_once)
        admin_engine.dispose()

    assert terminated["count"] == 1
    assert stats["status"] == "stopped"
    assert stats["stop_reason"] == "max_tasks"
    assert stats["dispatch_errors"] == 1
    assert stats["last_error_type"] == "OperationalError"
    assert stats["jobs_completed"] == 1
    assert handler_calls == ["resume after terminated PostgreSQL backend"]
    persisted = pg_queue.get(created["job"]["id"])
    assert persisted["status"] == "completed"
    assert persisted["attempts"] == 1
    assert persisted["result"] == {
        "resumed_goal": "resume after terminated PostgreSQL backend"
    }
    assert persisted["lease_owner"] is None
    assert persisted["lease_until"] is None
    service.close()



def test_postgres_worker_service_recovers_after_repeated_database_outage_errors(
    pg_queue, monkeypatch
):
    created = pg_queue.enqueue(
        "integration.research",
        {"goal": "preserve queued work across repeated database outages"},
    )
    original_claim_next = pg_queue.claim_next
    failures_remaining = {"count": 3}
    claim_attempts = {"count": 0}

    def fail_during_outage(*args, **kwargs):
        claim_attempts["count"] += 1
        if failures_remaining["count"]:
            failures_remaining["count"] -= 1
            # Discard every pooled connection as a real reconnect path would.
            pg_queue.engine.dispose()
            raise OperationalError(
                "SELECT claim_next", {},
                OSError("simulated PostgreSQL server unavailable"),
            )
        return original_claim_next(*args, **kwargs)

    monkeypatch.setattr(pg_queue, "claim_next", fail_during_outage)
    handler_calls = []
    registry = WorkerRegistry()

    def handler(payload, context):
        handler_calls.append(payload["goal"])
        return {"recovered_goal": payload["goal"]}

    registry.register(
        WorkerDefinition(
            "postgres-repeated-outage-worker",
            "PostgreSQL repeated outage recovery worker",
            "researcher",
            ("integration.research",),
            ("repeated-outage-recovery",),
            "mock",
        ),
        handler,
    )
    service = WorkerService(
        WorkerDispatcher(pg_queue, registry),
        "postgres-repeated-outage-runtime",
        idle_poll_seconds=0.01,
        initial_error_backoff_seconds=0.01,
        max_error_backoff_seconds=0.04,
    )

    stats = service.run_forever(max_tasks=1, max_runtime_seconds=5)

    assert claim_attempts["count"] == 4
    assert stats["status"] == "stopped"
    assert stats["stop_reason"] == "max_tasks"
    assert stats["dispatch_errors"] == 3
    assert stats["last_error_type"] == "OperationalError"
    assert stats["jobs_completed"] == 1
    assert stats["processed_tasks"] == 1
    assert handler_calls == [
        "preserve queued work across repeated database outages"
    ]
    persisted = pg_queue.get(created["job"]["id"])
    assert persisted["status"] == "completed"
    assert persisted["attempts"] == 1
    assert persisted["result"] == {
        "recovered_goal": "preserve queued work across repeated database outages"
    }
    assert persisted["lease_owner"] is None
    assert persisted["lease_until"] is None
    service.close()



def test_postgres_worker_recovers_after_actual_server_process_restart(
    pg_queue, monkeypatch
):
    container_id = os.getenv("GEOLINK_TEST_POSTGRES_RESTART_CONTAINER", "").strip()
    if not container_id:
        pytest.skip("dedicated PostgreSQL container restart was not enabled")
    if len(container_id) > 128 or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for ch in container_id):
        raise ValueError("PostgreSQL restart container identifier is invalid")

    created = pg_queue.enqueue(
        "integration.research",
        {"goal": "resume durable work after PostgreSQL server restart"},
    )
    original_claim_next = pg_queue.claim_next
    outage_seen = threading.Event()
    observed_errors = {"count": 0}

    def observe_real_database_outage(*args, **kwargs):
        try:
            return original_claim_next(*args, **kwargs)
        except OperationalError:
            observed_errors["count"] += 1
            outage_seen.set()
            raise

    monkeypatch.setattr(pg_queue, "claim_next", observe_real_database_outage)
    handler_calls = []
    registry = WorkerRegistry()

    def handler(payload, context):
        handler_calls.append(payload["goal"])
        return {"recovered_after_restart": payload["goal"]}

    registry.register(
        WorkerDefinition(
            "postgres-server-restart-worker",
            "PostgreSQL server restart recovery worker",
            "researcher",
            ("integration.research",),
            ("server-restart-recovery",),
            "mock",
        ),
        handler,
    )
    service = WorkerService(
        WorkerDispatcher(pg_queue, registry),
        "postgres-server-restart-runtime",
        idle_poll_seconds=0.02,
        initial_error_backoff_seconds=0.05,
        max_error_backoff_seconds=0.5,
    )
    outcome = {}
    worker_thread = threading.Thread(
        target=lambda: outcome.update(
            service.run_forever(max_tasks=1, max_runtime_seconds=25)
        ),
        name="geolink-postgres-restart-recovery-test",
        daemon=True,
    )
    container_stopped = False
    outage_observed = False

    try:
        subprocess.run(
            ["docker", "stop", "--time", "1", container_id],
            check=True, capture_output=True, text=True, timeout=20,
        )
        container_stopped = True
        worker_thread.start()
        outage_observed = outage_seen.wait(timeout=15)
    finally:
        if container_stopped:
            subprocess.run(
                ["docker", "start", container_id],
                check=True, capture_output=True, text=True, timeout=30,
            )
        if worker_thread.ident is not None:
            worker_thread.join(timeout=30)
            if worker_thread.is_alive():
                service.request_stop()
                worker_thread.join(timeout=5)

    try:
        assert outage_observed, "WorkerService did not observe a real PostgreSQL server outage"
        assert not worker_thread.is_alive(), "WorkerService did not finish after PostgreSQL restart"
        assert outcome["status"] == "stopped"
        assert outcome["stop_reason"] == "max_tasks"
        assert outcome["dispatch_errors"] >= 1
        assert outcome["last_error_type"] == "OperationalError"
        assert outcome["jobs_completed"] == 1
        assert observed_errors["count"] >= 1
        assert handler_calls == [
            "resume durable work after PostgreSQL server restart"
        ]
        persisted = pg_queue.get(created["job"]["id"])
        assert persisted["status"] == "completed"
        assert persisted["attempts"] == 1
        assert persisted["result"] == {
            "recovered_after_restart": "resume durable work after PostgreSQL server restart"
        }
        assert persisted["lease_owner"] is None
        assert persisted["lease_until"] is None
    finally:
        service.close()
