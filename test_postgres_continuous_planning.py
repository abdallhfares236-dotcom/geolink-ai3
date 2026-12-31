"""PostgreSQL integration tests for shared continuous-planning metadata and fenced writes."""
import json
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from agent_team_manager import AgentTeamManager, TeamDefinition, TeamPlanStep
from continuous_planning import ContinuousPlanningEngine
from postgres_planner_lease import PlannerLeaseUnavailable, PlannerLeaseLost
from postgres_planning_store import PostgreSQLPlanningConnection
from postgres_task_queue import PostgreSQLTaskQueue
from postgres_planning_migration import migrate_sqlite_planning_to_postgres
from task_queue import LeaseError, SQLiteTaskQueue
from worker_runtime import WorkerDefinition, WorkerRegistry


def _builder(objective, context):
    return (
        TeamPlanStep("step_a", "worker_a", "work.task", {"objective": objective}),
        TeamPlanStep("step_b", "worker_a", "work.task", {"objective": objective, "phase": 2},
                     depends_on=("step_a",)),
    )


@pytest.fixture
def postgres_planning():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    parsed = make_url(url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    schema = "geolink_plan_" + uuid.uuid4().hex[:12]
    admin = create_engine(parsed, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query).render_as_string(hide_password=False)

    def build(owner, lease_seconds=30.0):
        queue = PostgreSQLTaskQueue(scoped_url, initialize=True)
        workers = WorkerRegistry()
        workers.register(
            WorkerDefinition("worker_a", "Worker A", "general", ("work.task",), model_provider="mock"),
            lambda payload, context: {"ok": True},
        )
        manager = AgentTeamManager(workers, queue)
        manager.register_team(TeamDefinition("core_team", "Core team", ("worker_a",)))
        engine = ContinuousPlanningEngine(
            manager, database_url=scoped_url, planner_owner_id=owner,
            planner_lease_name="integration-planner",
            planner_lease_seconds=lease_seconds,
        )
        return queue, engine

    try:
        yield build
    finally:
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_postgres_planning_state_and_events_survive_engine_recreation(postgres_planning):
    queue1, engine1 = postgres_planning("planner-host-a")
    created = engine1.create_goal("goal_shared", "Persist shared planning state", "core_team", _builder)
    assert created["status"] == "queued"
    first_job = queue1.claim_next("worker-host-1", task_types=("work.task",))
    assert first_job is not None
    engine1.close()
    queue1.close()

    queue2, engine2 = postgres_planning("planner-host-b")
    restored = engine2.get_goal("goal_shared")
    assert restored["revision"] == 1
    assert restored["steps"][0]["job_id"] == first_job["id"]
    assert any(event["event_type"] == "goal_created" for event in engine2.list_events("goal_shared"))

    queue2.complete(first_job["id"], "worker-host-1", {"verified": True},
                     lease_token=first_job["lease_token"])
    advanced = engine2.dispatch_ready("goal_shared")
    assert [step["status"] for step in advanced["steps"]] == ["completed", "queued"]
    assert len(queue2.list_jobs()) == 2
    engine2.close()
    queue2.close()


def test_second_planner_cannot_transition_while_another_owner_holds_lease(postgres_planning):
    queue_a, engine_a = postgres_planning("planner-host-a")
    queue_b, engine_b = postgres_planning("planner-host-b")
    held = engine_a._planner_lease.acquire(
        engine_a._planner_lease_name, engine_a._planner_owner_id, lease_seconds=60,
    )
    try:
        with pytest.raises(PlannerLeaseUnavailable):
            engine_b.create_goal("goal_contended", "Must not race", "core_team", _builder)
    finally:
        engine_a._planner_lease.release(
            engine_a._planner_lease_name, engine_a._planner_owner_id, held["fencing_token"],
        )
    state = engine_b.create_goal("goal_contended", "Can proceed after lease release", "core_team", _builder)
    assert state["goal_id"] == "goal_contended"
    engine_a.close()
    engine_b.close()
    queue_a.close()
    queue_b.close()


def test_stale_fencing_token_cannot_write_planning_metadata(postgres_planning):
    queue, engine = postgres_planning("planner-host-a")
    stale = engine._planner_lease.acquire(
        engine._planner_lease_name, engine._planner_owner_id, lease_seconds=60,
    )
    with engine._pg_engine.begin() as conn:
        conn.execute(text("""
            UPDATE geolink_scheduler_leases
            SET lease_expires_at=clock_timestamp() - INTERVAL '1 second'
            WHERE scheduler_name=:name
        """), {"name": engine._planner_lease_name})
    successor = engine._planner_lease.acquire(
        engine._planner_lease_name, "planner-host-successor", lease_seconds=60,
    )
    assert successor["fencing_token"] > stale["fencing_token"]
    connection = PostgreSQLPlanningConnection(
        engine._pg_engine, lease_name=engine._planner_lease_name,
        owner_id=engine._planner_owner_id, fencing_token=stale["fencing_token"],
    )
    try:
        with pytest.raises(PlannerLeaseLost):
            connection.execute(
                "INSERT INTO geolink_goals VALUES(?,?,?,?,?,?)",
                ("goal_stale", "stale write", "core_team", 1, 1.0, 1.0),
            )
    finally:
        connection.close()
        engine._planner_lease.release(
            engine._planner_lease_name, "planner-host-successor", successor["fencing_token"],
        )
        engine.close()
        queue.close()



def test_planner_lease_heartbeat_supports_long_model_plan_builder(postgres_planning):
    import time

    queue, engine = postgres_planning("planner-long-builder", lease_seconds=1.0)

    def slow_builder(objective, context):
        time.sleep(1.3)
        return _builder(objective, context)

    state = engine.create_goal(
        "goal_long_builder", "Hold planner ownership during a slow model plan",
        "core_team", slow_builder,
    )
    assert state["status"] == "queued"
    assert len(queue.list_jobs()) == 1
    engine.close()
    queue.close()



def test_sqlite_queue_and_planning_state_migrate_idempotently_to_postgres(
    postgres_planning, tmp_path,
):
    source_queue_path = str(tmp_path / "legacy-queue.sqlite3")
    source_planning_path = str(tmp_path / "legacy-planning.sqlite3")
    source_queue = SQLiteTaskQueue(source_queue_path)
    workers = WorkerRegistry()
    workers.register(
        WorkerDefinition("worker_a", "Worker A", "general", ("work.task",), model_provider="mock"),
        lambda payload, context: {"ok": True},
    )
    manager = AgentTeamManager(workers, source_queue)
    manager.register_team(TeamDefinition("core_team", "Core team", ("worker_a",)))
    source_engine = ContinuousPlanningEngine(manager, database_path=source_planning_path)
    created = source_engine.create_goal(
        "goal_migrate", "Migrate active planning state and queued work",
        "core_team", _builder,
    )
    legacy_running = source_queue.claim_next("legacy-worker", task_types=("work.task",))
    assert legacy_running is not None
    old_lease_token = legacy_running["lease_token"]
    source_engine.close()

    target_queue, target_engine = postgres_planning("migration-target")
    target_url = target_queue.engine.url.render_as_string(hide_password=False)
    target_engine.close()
    target_queue.close()

    first_counts = migrate_sqlite_planning_to_postgres(
        source_planning_path, target_url, source_queue_path=source_queue_path,
    )
    second_counts = migrate_sqlite_planning_to_postgres(
        source_planning_path, target_url, source_queue_path=source_queue_path,
    )
    assert first_counts == second_counts
    assert first_counts["geolink_goals"] == 1
    assert first_counts["geolink_plan_revisions"] == 1
    assert first_counts["geolink_plan_jobs"] == 1
    assert first_counts["geolink_jobs"] == 1

    queue, engine = postgres_planning("migration-recovery")
    restored = engine.get_goal("goal_migrate")
    assert restored["revision"] == 1
    mapped_job_id = restored["steps"][0]["job_id"]
    assert mapped_job_id == created["steps"][0]["job_id"]

    recovered = queue.claim_next("postgres-worker", task_types=("work.task",))
    assert recovered is not None
    assert recovered["id"] == mapped_job_id
    assert recovered["attempts"] == 2
    assert recovered["lease_token"] != old_lease_token
    queue.complete(
        recovered["id"], "postgres-worker", {"migrated": True},
        lease_token=recovered["lease_token"],
    )
    engine.dispatch_ready("goal_migrate")
    second = queue.claim_next("postgres-worker", task_types=("work.task",))
    assert second is not None
    queue.complete(
        second["id"], "postgres-worker", {"migrated": True},
        lease_token=second["lease_token"],
    )
    final = engine.advance("goal_migrate", _builder)
    assert final["status"] == "completed"

    with engine._pg_engine.begin() as connection:
        connection.execute(text("""
            UPDATE geolink_goals SET objective='conflicting target content'
            WHERE goal_id='goal_migrate'
        """))
    with pytest.raises(ValueError, match="conflicting target row"):
        migrate_sqlite_planning_to_postgres(
            source_planning_path, target_url, source_queue_path=source_queue_path,
        )
    engine.close()
    queue.close()


def _attempt_planner_from_separate_process(database_url, result_queue):
    """Try a planning transition using a fresh process and independent DB pools."""
    queue = PostgreSQLTaskQueue(database_url, initialize=True)
    workers = WorkerRegistry()
    workers.register(
        WorkerDefinition("worker_a", "Worker A", "general", ("work.task",), model_provider="mock"),
        lambda payload, context: {"ok": True},
    )
    manager = AgentTeamManager(workers, queue)
    manager.register_team(TeamDefinition("core_team", "Core team", ("worker_a",)))
    engine = ContinuousPlanningEngine(
        manager, database_url=database_url, planner_owner_id="planner-process-b",
        planner_lease_name="integration-planner", planner_lease_seconds=30,
    )
    try:
        engine.create_goal("goal_process_contended", "Must respect the other process lease",
                           "core_team", _builder)
        result_queue.put("unexpectedly_acquired")
    except Exception as exc:
        result_queue.put(type(exc).__name__)
    finally:
        engine.close()
        queue.close()


def test_postgres_planner_lease_serializes_independent_processes(postgres_planning):
    """Exercise the shared PostgreSQL lease across OS processes, not just objects."""
    import multiprocessing

    queue_a, engine_a = postgres_planning("planner-process-a")
    held = engine_a._planner_lease.acquire(
        engine_a._planner_lease_name, engine_a._planner_owner_id, lease_seconds=30,
    )
    database_url = queue_a.engine.url.render_as_string(hide_password=False)
    context = multiprocessing.get_context("spawn")
    results = context.Queue()
    process = context.Process(
        target=_attempt_planner_from_separate_process,
        args=(database_url, results),
    )
    try:
        process.start()
        process.join(timeout=25)
        assert not process.is_alive(), "competing planner process did not exit"
        assert process.exitcode == 0
        assert results.get(timeout=3) == "PlannerLeaseUnavailable"
    finally:
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
        engine_a._planner_lease.release(
            engine_a._planner_lease_name, engine_a._planner_owner_id, held["fencing_token"],
        )
        engine_a.close()
        queue_a.close()
        results.close()


def test_postgres_dispatch_recovers_queue_job_after_mapping_write_interruption(postgres_planning):
    """A retry must attach the already-enqueued idempotent job instead of duplicating it."""
    queue, engine = postgres_planning("planner-dispatch-recovery")
    original_enqueue = engine.manager.enqueue_ready_steps
    interrupted = {}

    def enqueue_then_interrupt(*args, **kwargs):
        scheduled = original_enqueue(*args, **kwargs)
        interrupted["job_id"] = scheduled[0]["job"]["id"]
        raise RuntimeError("simulated process interruption after queue commit")

    engine.manager.enqueue_ready_steps = enqueue_then_interrupt
    try:
        with pytest.raises(RuntimeError, match="simulated process interruption"):
            engine.create_goal(
                "goal_dispatch_recovery", "Recover dispatch mapping after interruption",
                "core_team", _builder,
            )
    finally:
        engine.manager.enqueue_ready_steps = original_enqueue

    recovered = engine.dispatch_ready("goal_dispatch_recovery")
    assert recovered["steps"][0]["job_id"] == interrupted["job_id"]
    jobs = queue.list_jobs()
    assert len(jobs) == 1
    assert jobs[0]["id"] == interrupted["job_id"]
    assert jobs[0]["status"] == "queued"
    engine.close()
    queue.close()


def _drain_postgres_queue_from_process(database_url, worker_id, result_queue):
    """Claim and complete all currently available jobs using an independent worker pool."""
    queue = PostgreSQLTaskQueue(database_url, initialize=True)
    claimed = []
    try:
        while True:
            job = queue.claim_next(worker_id, task_types=("work.task",))
            if job is None:
                break
            claimed.append(job["id"])
            queue.complete(
                job["id"], worker_id, {"worker": worker_id},
                lease_token=job["lease_token"],
            )
        result_queue.put(claimed)
    finally:
        queue.close()


def test_postgres_queue_distributes_jobs_across_independent_worker_processes(postgres_planning):
    """Several processes sharing PostgreSQL must claim every job once and complete it."""
    import multiprocessing

    queue, engine = postgres_planning("planner-worker-distribution")
    expected = {
        queue.enqueue(
            "work.task", {"sequence": index},
            idempotency_key=f"multiprocess-worker-job-{index}",
        )["job"]["id"]
        for index in range(12)
    }
    database_url = queue.engine.url.render_as_string(hide_password=False)
    context = multiprocessing.get_context("spawn")
    results = context.Queue()
    processes = [
        context.Process(
            target=_drain_postgres_queue_from_process,
            args=(database_url, f"worker-process-{index}", results),
        )
        for index in range(4)
    ]
    try:
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=30)
            assert not process.is_alive(), "worker process did not exit"
            assert process.exitcode == 0
        claimed = []
        for _ in processes:
            claimed.extend(results.get(timeout=5))
        assert set(claimed) == expected
        assert len(claimed) == len(set(claimed)) == len(expected)
        assert all(job["status"] == "completed" for job in queue.list_jobs())
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
        results.close()
        engine.close()
        queue.close()



def test_postgres_dispatch_metadata_and_outbox_commit_atomically_after_queue_enqueue(
    postgres_planning, monkeypatch,
):
    """A rollback leaves the idempotent queue job; retry commits one metadata/outbox unit."""
    queue, engine = postgres_planning("planner-atomic-dispatch")
    original_record_event = engine._record_event

    def fail_dispatch_event(conn, goal_id, revision, event_type, detail):
        if event_type == "plan_refreshed":
            raise RuntimeError("simulated planner metadata interruption")
        return original_record_event(conn, goal_id, revision, event_type, detail)

    monkeypatch.setattr(engine, "_record_event", fail_dispatch_event)
    try:
        with pytest.raises(RuntimeError, match="simulated planner metadata interruption"):
            engine.create_goal(
                "goal_atomic_dispatch", "Verify atomic planner metadata and outbox",
                "core_team", _builder,
            )
        assert len(queue.list_jobs()) == 1
        with engine._pg_engine.connect() as conn:
            assert conn.execute(text(
                "SELECT COUNT(*) FROM geolink_plan_jobs WHERE goal_id=:goal"
            ), {"goal": "goal_atomic_dispatch"}).scalar_one() == 0
            assert conn.execute(text(
                "SELECT COUNT(*) FROM geolink_plan_outbox WHERE goal_id=:goal"
            ), {"goal": "goal_atomic_dispatch"}).scalar_one() == 0
            assert conn.execute(text(
                "SELECT status FROM geolink_plan_revisions WHERE goal_id=:goal AND revision=1"
            ), {"goal": "goal_atomic_dispatch"}).scalar_one() == "pending"

        monkeypatch.setattr(engine, "_record_event", original_record_event)
        recovered = engine.dispatch_ready("goal_atomic_dispatch")
        assert recovered["status"] == "queued"
        assert len(queue.list_jobs()) == 1
        with engine._pg_engine.connect() as conn:
            assert conn.execute(text(
                "SELECT COUNT(*) FROM geolink_plan_jobs WHERE goal_id=:goal"
            ), {"goal": "goal_atomic_dispatch"}).scalar_one() == 1
            assert conn.execute(text(
                "SELECT COUNT(*) FROM geolink_plan_outbox WHERE goal_id=:goal"
            ), {"goal": "goal_atomic_dispatch"}).scalar_one() == 1
            row = conn.execute(text(
                "SELECT event_type,payload_json FROM geolink_plan_outbox WHERE goal_id=:goal"
            ), {"goal": "goal_atomic_dispatch"}).mappings().one()
            assert row["event_type"] == "plan_dispatch_recorded"
            payload = json.loads(row["payload_json"])
            assert payload["status"] == "queued"
            assert len(payload["jobs"]) == 1
    finally:
        engine.close()
        queue.close()


def test_postgres_goal_recovers_after_planner_and_worker_restart_without_duplicate_dispatch(
    postgres_planning,
):
    queue_before, planner_before = postgres_planning("planner-before-restart")
    created = planner_before.create_goal(
        "goal_crash_recovery",
        "Recover durable goal after planner and worker crash",
        "core_team",
        _builder,
    )
    first_step = created["steps"][0]
    crashed_claim = queue_before.claim_next("worker-before-crash", lease_seconds=30)
    assert crashed_claim is not None
    assert crashed_claim["id"] == first_step["job_id"]

    # Simulate abrupt worker death: its persisted lease expires while the job remains durable.
    with queue_before.engine.begin() as connection:
        connection.execute(text("""
            UPDATE geolink_jobs
            SET lease_until = EXTRACT(EPOCH FROM clock_timestamp()) - 1
            WHERE id = :job_id AND status = 'running'
        """), {"job_id": crashed_claim["id"]})

    planner_before.close()
    queue_before.close()

    # A fresh planner process reopens the same PostgreSQL control plane.
    queue_after, planner_after = postgres_planning("planner-after-restart")
    restored = planner_after.get_goal("goal_crash_recovery")
    assert restored["steps"][0]["job_id"] == crashed_claim["id"]

    recovered_claim = queue_after.claim_next(
        "worker-after-restart", task_types=("work.task",), lease_seconds=30,
    )
    assert recovered_claim is not None
    assert recovered_claim["id"] == crashed_claim["id"]
    assert recovered_claim["attempts"] == crashed_claim["attempts"] + 1
    assert recovered_claim["lease_token"] != crashed_claim["lease_token"]

    with pytest.raises(LeaseError):
        queue_after.complete(
            crashed_claim["id"], "worker-before-crash", {"stale": True},
            lease_token=crashed_claim["lease_token"],
        )

    queue_after.complete(
        recovered_claim["id"], "worker-after-restart", {"verified": True},
        lease_token=recovered_claim["lease_token"],
    )
    advanced = planner_after.dispatch_ready("goal_crash_recovery")
    assert [step["status"] for step in advanced["steps"]] == ["completed", "queued"]
    assert len(queue_after.list_jobs()) == 2

    # Replaying dispatch must not create a second queue job for the dependent step.
    replayed = planner_after.dispatch_ready("goal_crash_recovery")
    assert [step["job_id"] for step in replayed["steps"]] == [
        step["job_id"] for step in advanced["steps"]
    ]
    assert len(queue_after.list_jobs()) == 2

    planner_after.close()
    queue_after.close()
