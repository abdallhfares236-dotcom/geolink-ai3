"""Integration tests run only against a dedicated disposable PostgreSQL database."""
import os
import threading
import time
import uuid

import pytest
from sqlalchemy import create_engine, text, event
from sqlalchemy.engine import make_url

from postgres_task_queue import PostgreSQLTaskQueue
from task_queue import LeaseError, TaskQueueError


def test_postgres_queue_constructor_is_read_only_by_default():
    class NoDDL:
        def begin(self):
            raise AssertionError("runtime constructor must not issue schema DDL")

    queue = PostgreSQLTaskQueue("postgresql://user:pass@localhost/db", engine=NoDDL())
    assert queue.engine.__class__ is NoDDL


@pytest.fixture
def pg_queue():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_test_" + uuid.uuid4().hex[:12]
    admin = create_engine(url, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    parsed = make_url(url)
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query)
    queue = PostgreSQLTaskQueue(scoped_url.render_as_string(hide_password=False), initialize=True)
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


def test_postgres_expired_worker_lease_is_reclaimed_with_new_fencing_token(pg_queue):
    job = pg_queue.enqueue("work.task", {"v": "recover-after-worker-crash"})["job"]
    crashed_worker_claim = pg_queue.claim_next("crashed-worker", lease_seconds=30)
    assert crashed_worker_claim["id"] == job["id"]
    assert crashed_worker_claim["attempts"] == 1

    # Simulate process death after claim: the lease expires without a completion/failure.
    with pg_queue.engine.begin() as connection:
        connection.execute(text("""
            UPDATE geolink_jobs
            SET lease_until=EXTRACT(EPOCH FROM clock_timestamp()) - 1
            WHERE id=:job_id AND status='running'
        """), {"job_id": job["id"]})

    replacement_claim = pg_queue.claim_next("replacement-worker", lease_seconds=30)
    assert replacement_claim is not None
    assert replacement_claim["id"] == job["id"]
    assert replacement_claim["attempts"] == 2
    assert replacement_claim["lease_token"] != crashed_worker_claim["lease_token"]

    # The stale worker is fenced out; only the replacement owner can mutate the job.
    assert pg_queue.heartbeat(
        job["id"], "crashed-worker", lease_token=crashed_worker_claim["lease_token"],
    ) is False
    with pytest.raises(LeaseError):
        pg_queue.complete(
            job["id"], "crashed-worker", {"stale": True},
            lease_token=crashed_worker_claim["lease_token"],
        )

    completed = pg_queue.complete(
        job["id"], "replacement-worker", {"recovered": True},
        lease_token=replacement_claim["lease_token"],
    )
    assert completed["status"] == "completed"
    assert completed["result"] == {"recovered": True}


def test_postgres_expired_lease_is_reclaimed_by_only_one_concurrent_worker(pg_queue):
    job = pg_queue.enqueue("work.task", {"v": "single-reclaimer"})["job"]
    crashed_claim = pg_queue.claim_next("crashed-worker", lease_seconds=30)
    assert crashed_claim["id"] == job["id"]

    # Expire the lease without allowing the original worker to report an outcome.
    with pg_queue.engine.begin() as connection:
        connection.execute(text("""
            UPDATE geolink_jobs
            SET lease_until=EXTRACT(EPOCH FROM clock_timestamp()) - 1
            WHERE id=:job_id AND status='running'
        """), {"job_id": job["id"]})

    start = threading.Barrier(3)
    outcomes = []
    errors = []
    outcomes_lock = threading.Lock()

    def reclaim(worker_id):
        try:
            start.wait(timeout=5)
            claim = pg_queue.claim_next(worker_id, lease_seconds=30)
            with outcomes_lock:
                outcomes.append((worker_id, claim))
        except Exception as exc:  # surface thread failures in the test thread
            with outcomes_lock:
                errors.append(exc)

    workers = [
        threading.Thread(target=reclaim, args=("replacement-a",)),
        threading.Thread(target=reclaim, args=("replacement-b",)),
    ]
    for worker in workers:
        worker.start()
    start.wait(timeout=5)
    for worker in workers:
        worker.join(timeout=10)
        assert not worker.is_alive(), "concurrent lease-recovery worker did not finish"

    assert errors == []
    assert len(outcomes) == 2
    winners = [(worker_id, claim) for worker_id, claim in outcomes if claim is not None]
    assert len(winners) == 1
    winner_id, winner_claim = winners[0]
    assert winner_claim["id"] == job["id"]
    assert winner_claim["attempts"] == 2
    assert winner_claim["lease_token"] != crashed_claim["lease_token"]
    assert sum(claim is None for _, claim in outcomes) == 1

    persisted = pg_queue.get(job["id"])
    assert persisted["status"] == "running"
    assert persisted["attempts"] == 2
    assert persisted["lease_owner"] == winner_id


def test_postgres_expired_lease_at_attempt_limit_becomes_terminal(pg_queue):
    job = pg_queue.enqueue(
        "work.task", {"v": "do-not-retry-forever"}, max_attempts=1,
    )["job"]
    last_claim = pg_queue.claim_next("last-worker", lease_seconds=30)
    assert last_claim["id"] == job["id"]
    assert last_claim["attempts"] == 1

    # Simulate the only allowed worker attempt dying before it can report a result.
    with pg_queue.engine.begin() as connection:
        connection.execute(text("""
            UPDATE geolink_jobs
            SET lease_until=EXTRACT(EPOCH FROM clock_timestamp()) - 1
            WHERE id=:job_id AND status='running'
        """), {"job_id": job["id"]})

    # Claiming triggers expiry reconciliation, but must not issue a second attempt.
    assert pg_queue.claim_next("must-not-run", lease_seconds=30) is None
    terminal = pg_queue.get(job["id"])
    assert terminal["status"] == "failed"
    assert terminal["attempts"] == 1
    assert terminal["lease_owner"] is None
    assert terminal["lease_until"] is None
    assert terminal["last_error"] == "worker lease expired; retry limit reached"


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



def test_postgres_complete_with_outcome_atomically_writes_outbox_and_claims_it(pg_queue):
    job = pg_queue.enqueue("work.task", {"value": "complete"})["job"]
    claim = pg_queue.claim_next("worker-a", lease_seconds=30)
    completed = pg_queue.complete_with_outcome(
        job["id"], "worker-a", {"ok": True},
        lease_token=claim["lease_token"],
        outcome={"agent_id": "coding_worker", "source": "mock_simulation"},
    )

    assert completed["status"] == "completed"
    events = pg_queue.list_evaluation_outbox()
    assert len(events) == 1
    assert events[0]["event_id"] == f"worker-outcome:{job['id']}"
    assert events[0]["agent_id"] == "coding_worker"
    assert events[0]["passed"] is True
    assert events[0]["verified"] is False
    assert events[0]["evidence_ref"] == f"queue://jobs/{job['id']}"
    assert events[0]["delivered_at"] is None

    claimed = pg_queue.claim_evaluation_outbox("outbox-worker")
    assert len(claimed) == 1
    assert claimed[0]["claim_token"]
    assert pg_queue.mark_evaluation_outbox_delivered(
        claimed[0]["event_id"], claimed[0]["claim_token"]
    ) is True
    assert pg_queue.list_evaluation_outbox()[0]["delivered_at"] is not None


def test_postgres_final_failure_emits_outbox_but_retry_attempt_does_not(pg_queue):
    job = pg_queue.enqueue("work.task", {"value": "fail"}, max_attempts=2)["job"]
    first_claim = pg_queue.claim_next("worker-a", lease_seconds=30)
    retry = pg_queue.fail_with_outcome(
        job["id"], "worker-a", "transient failure",
        outcome={"agent_id": "coding_worker", "source": "production_task"},
        retryable=True, lease_token=first_claim["lease_token"],
    )
    assert retry["status"] == "queued"
    assert pg_queue.list_evaluation_outbox() == []

    second_claim = pg_queue.claim_next("worker-a", lease_seconds=30)
    failed = pg_queue.fail_with_outcome(
        job["id"], "worker-a", "terminal failure",
        outcome={"agent_id": "coding_worker", "source": "production_task"},
        retryable=True, lease_token=second_claim["lease_token"],
    )
    assert failed["status"] == "failed"
    events = pg_queue.list_evaluation_outbox()
    assert len(events) == 1
    assert events[0]["passed"] is False
    assert events[0]["verified"] is False


def test_postgres_outbox_insert_failure_rolls_back_task_completion(pg_queue):
    job = pg_queue.enqueue("work.task", {"value": "atomic"})["job"]
    claim = pg_queue.claim_next("worker-a", lease_seconds=30)
    with pytest.raises(ValueError, match="unsupported worker outcome source"):
        pg_queue.complete_with_outcome(
            job["id"], "worker-a", {"ok": True},
            lease_token=claim["lease_token"],
            outcome={"agent_id": "coding_worker", "source": "untrusted"},
        )
    assert pg_queue.get(job["id"])["status"] == "running"
    assert pg_queue.list_evaluation_outbox() == []


def _completed_outbox_event(pg_queue, value="outbox-reliability"):
    job = pg_queue.enqueue("work.task", {"value": value})["job"]
    claim = pg_queue.claim_next("worker-a", lease_seconds=30)
    pg_queue.complete_with_outcome(
        job["id"], "worker-a", {"ok": True},
        lease_token=claim["lease_token"],
        outcome={"agent_id": "coding_worker", "source": "mock_simulation"},
    )
    return f"worker-outcome:{job['id']}"


def test_evaluation_outbox_failure_uses_backoff_and_releases_claim(pg_queue):
    event_id = _completed_outbox_event(pg_queue)
    claimed = pg_queue.claim_evaluation_outbox("outbox-worker", limit=1)[0]
    assert pg_queue.mark_evaluation_outbox_failed(
        event_id, claimed["claim_token"], "TimeoutError", retry_delay_seconds=3,
    ) is True
    row = next(item for item in pg_queue.list_evaluation_outbox() if item["event_id"] == event_id)
    assert row["attempts"] == 1
    with pg_queue.engine.connect() as conn:
        remaining = conn.execute(text("""
            SELECT available_at - EXTRACT(EPOCH FROM clock_timestamp())
            FROM geolink_agent_evaluation_outbox WHERE event_id=:event_id
        """), {"event_id": event_id}).scalar_one()
    assert 2.0 <= remaining <= 3.0
    assert row["dead_lettered_at"] is None
    assert pg_queue.claim_evaluation_outbox("outbox-worker", limit=1) == []

    with pg_queue.engine.begin() as conn:
        conn.execute(text("""
            UPDATE geolink_agent_evaluation_outbox
            SET available_at=EXTRACT(EPOCH FROM clock_timestamp())
            WHERE event_id=:event_id
        """), {"event_id": event_id})
    retried = pg_queue.claim_evaluation_outbox("outbox-worker", limit=1)
    assert len(retried) == 1
    assert retried[0]["attempts"] == 2
    assert retried[0]["claim_token"] != claimed["claim_token"]


def test_evaluation_outbox_dead_letters_at_attempt_limit_and_requires_audited_requeue(pg_queue):
    event_id = _completed_outbox_event(pg_queue, "dead-letter")
    with pg_queue.engine.begin() as conn:
        conn.execute(text("""
            UPDATE geolink_agent_evaluation_outbox SET max_attempts=1
            WHERE event_id=:event_id
        """), {"event_id": event_id})
    claimed = pg_queue.claim_evaluation_outbox("outbox-worker", limit=1)[0]
    assert pg_queue.mark_evaluation_outbox_failed(
        event_id, claimed["claim_token"], "PermanentError",
    ) is True
    dead = pg_queue.list_dead_lettered_evaluation_outbox()
    assert len(dead) == 1
    assert dead[0]["event_id"] == event_id
    assert pg_queue.claim_evaluation_outbox("another-worker", limit=10) == []

    assert pg_queue.requeue_dead_lettered_evaluation_outbox(
        event_id, operator_id="ops-admin", reason_code="review_completed",
    ) is True
    assert pg_queue.list_dead_lettered_evaluation_outbox() == []
    with pg_queue.engine.connect() as conn:
        audit = conn.execute(text("""
            SELECT outbox_event_id,operator_id,action,reason_code
            FROM geolink_evaluation_outbox_operator_events
        """)).mappings().one()
    assert dict(audit) == {
        "outbox_event_id": event_id,
        "operator_id": "ops-admin",
        "action": "requeued",
        "reason_code": "review_completed",
    }

    with pg_queue.engine.begin() as conn:
        with pytest.raises(Exception, match="append-only"):
            conn.execute(text("""
                UPDATE geolink_evaluation_outbox_operator_events
                SET reason_code='tampered'
            """))
    with pg_queue.engine.begin() as conn:
        with pytest.raises(Exception, match="append-only"):
            conn.execute(text("DELETE FROM geolink_evaluation_outbox_operator_events"))
    retried = pg_queue.claim_evaluation_outbox("operator-approved-worker", limit=1)
    assert len(retried) == 1
    assert retried[0]["attempts"] == 1


def test_expired_final_evaluation_outbox_claim_is_dead_lettered(pg_queue):
    event_id = _completed_outbox_event(pg_queue, "expired-final")
    with pg_queue.engine.begin() as conn:
        conn.execute(text("""
            UPDATE geolink_agent_evaluation_outbox SET max_attempts=1
            WHERE event_id=:event_id
        """), {"event_id": event_id})
    claimed = pg_queue.claim_evaluation_outbox("outbox-worker", limit=1, lease_seconds=1)
    assert len(claimed) == 1
    time.sleep(1.1)
    assert pg_queue.claim_evaluation_outbox("replacement-worker", limit=1) == []
    dead = pg_queue.list_dead_lettered_evaluation_outbox()
    assert [row["event_id"] for row in dead] == [event_id]


def test_evaluation_outbox_rejects_unbounded_failure_metadata(pg_queue):
    event_id = _completed_outbox_event(pg_queue, "bad-error")
    claimed = pg_queue.claim_evaluation_outbox("outbox-worker", limit=1)[0]
    with pytest.raises(ValueError, match="exception class name"):
        pg_queue.mark_evaluation_outbox_failed(
            event_id, claimed["claim_token"], "Timeout: Authorization bearer secret",
        )



def test_expired_evaluation_outbox_claim_cannot_acknowledge_or_fail(pg_queue):
    event_id = _completed_outbox_event(pg_queue, "expired-claim")
    claimed = pg_queue.claim_evaluation_outbox("old-worker", limit=1, lease_seconds=1)[0]
    time.sleep(1.1)
    assert pg_queue.mark_evaluation_outbox_delivered(event_id, claimed["claim_token"]) is False
    assert pg_queue.mark_evaluation_outbox_failed(
        event_id, claimed["claim_token"], "TimeoutError",
    ) is False
    replacement = pg_queue.claim_evaluation_outbox("new-worker", limit=1)
    assert len(replacement) == 1
    assert replacement[0]["attempts"] == 2
    assert replacement[0]["claim_token"] != claimed["claim_token"]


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



def test_postgres_crashed_worker_lease_is_reclaimed_once_under_competing_workers(pg_queue):
    """A restarted worker may recover expired work, but only one worker may own it."""
    job = pg_queue.enqueue("work.task", {"scenario": "worker-crash"}, max_attempts=3)["job"]
    crashed = pg_queue.claim_next("worker-before-crash", lease_seconds=30)
    assert crashed is not None
    assert crashed["id"] == job["id"]

    # Deterministically simulate process death without sleeping or changing app clocks.
    with pg_queue.engine.begin() as connection:
        connection.execute(text("""
            UPDATE geolink_jobs
            SET lease_until = EXTRACT(EPOCH FROM clock_timestamp()) - 1
            WHERE id = :job_id AND status = 'running'
        """), {"job_id": job["id"]})

    barrier = threading.Barrier(3)
    recovered = []
    errors = []
    lock = threading.Lock()

    def restart_worker(worker_id):
        try:
            barrier.wait(timeout=5)
            claim = pg_queue.claim_next(worker_id, lease_seconds=30)
            if claim is not None:
                with lock:
                    recovered.append(claim)
        except Exception as exc:
            with lock:
                errors.append(exc)

    workers = [
        threading.Thread(target=restart_worker, args=("restart-worker-a",)),
        threading.Thread(target=restart_worker, args=("restart-worker-b",)),
    ]
    for worker in workers:
        worker.start()
    barrier.wait(timeout=5)
    for worker in workers:
        worker.join(timeout=10)
        assert not worker.is_alive(), "recovery worker did not finish"

    assert errors == []
    assert len(recovered) == 1
    replacement = recovered[0]
    assert replacement["id"] == job["id"]
    assert replacement["attempts"] == 2
    assert replacement["lease_token"] != crashed["lease_token"]

    # A late completion from the crashed process is fenced out.
    with pytest.raises(LeaseError):
        pg_queue.complete(
            job["id"], "worker-before-crash", {"stale": True},
            lease_token=crashed["lease_token"],
        )
    completed = pg_queue.complete(
        job["id"], replacement["lease_owner"], {"recovered": True},
        lease_token=replacement["lease_token"],
    )
    assert completed["status"] == "completed"


def test_postgres_crashed_worker_at_attempt_limit_becomes_terminal(pg_queue):
    job = pg_queue.enqueue("work.task", {"scenario": "crash-at-limit"}, max_attempts=1)["job"]
    crashed = pg_queue.claim_next("worker-at-limit", lease_seconds=30)
    assert crashed is not None
    with pg_queue.engine.begin() as connection:
        connection.execute(text("""
            UPDATE geolink_jobs
            SET lease_until = EXTRACT(EPOCH FROM clock_timestamp()) - 1
            WHERE id = :job_id AND status = 'running'
        """), {"job_id": job["id"]})

    assert pg_queue.claim_next("replacement-at-limit", lease_seconds=30) is None
    persisted = pg_queue.get(job["id"])
    assert persisted["status"] == "failed"
    assert persisted["attempts"] == 1
    assert persisted["lease_owner"] is None
    with pg_queue.engine.connect() as connection:
        stored_token = connection.execute(
            text("SELECT lease_token FROM geolink_jobs WHERE id = :job_id"),
            {"job_id": job["id"]},
        ).scalar_one()
    assert stored_token is None
    assert persisted["last_error"] == "worker lease expired; retry limit reached"


def test_postgres_evaluation_outbox_event_is_claimed_by_only_one_concurrent_worker(pg_queue):
    """Two independent outbox pollers must never own the same evidence event."""
    event_id = _completed_outbox_event(pg_queue, "round-six-single-outbox-claimant")
    start = threading.Barrier(3)
    outcomes = []
    errors = []
    outcomes_lock = threading.Lock()

    def claim(worker_id):
        try:
            start.wait(timeout=5)
            claimed = pg_queue.claim_evaluation_outbox(worker_id, limit=1)
            with outcomes_lock:
                outcomes.append((worker_id, claimed))
        except Exception as exc:
            with outcomes_lock:
                errors.append(exc)

    workers = [
        threading.Thread(target=claim, args=("outbox-worker-a",)),
        threading.Thread(target=claim, args=("outbox-worker-b",)),
    ]
    for worker in workers:
        worker.start()
    start.wait(timeout=5)
    for worker in workers:
        worker.join(timeout=10)
        assert not worker.is_alive(), "concurrent outbox claimant did not finish"

    assert errors == []
    assert len(outcomes) == 2
    winners = [(worker_id, events) for worker_id, events in outcomes if events]
    assert len(winners) == 1
    winner_id, events = winners[0]
    assert len(events) == 1
    assert events[0]["event_id"] == event_id
    assert events[0]["claim_owner"] == winner_id
    assert events[0]["attempts"] == 1

    persisted = next(
        row for row in pg_queue.list_evaluation_outbox()
        if row["event_id"] == event_id
    )
    assert persisted["claim_owner"] == winner_id
    assert persisted["claim_token"] == events[0]["claim_token"]
    assert persisted["attempts"] == 1


def test_postgres_release_claim_defers_before_execution_without_spending_attempt(pg_queue):
    queued = pg_queue.enqueue(
        "workforce.task",
        {"task_request": {"task_id": "staging-task-" + uuid.uuid4().hex}},
    )["job"]
    claim = pg_queue.claim_next("workforce-worker", lease_seconds=30)
    released = pg_queue.release_claim(
        queued["id"], "workforce-worker",
        lease_token=claim["lease_token"],
        retry_delay_seconds=0,
        reason="workforce_readiness_blocked:approval_missing",
    )
    assert released["status"] == "queued"
    assert released["attempts"] == 0
    assert released["lease_owner"] is None
    assert released["lease_token"] is None
    assert released["last_error"] == "workforce_readiness_blocked:approval_missing"
