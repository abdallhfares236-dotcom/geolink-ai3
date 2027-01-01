import sqlite3
import threading
import time

import task_queue
import pytest

from task_queue import LeaseError, SQLiteTaskQueue


def make_queue(tmp_path):
    return SQLiteTaskQueue(str(tmp_path / "jobs.sqlite3"))


def test_enqueue_is_persistent_and_idempotent(tmp_path):
    path = str(tmp_path / "jobs.sqlite3")
    queue = SQLiteTaskQueue(path)
    first = queue.enqueue("research", {"topic": "agents"}, idempotency_key="req-1")
    second = queue.enqueue("research", {"topic": "different"}, idempotency_key="req-1")

    assert first["created"] is True
    assert second["created"] is False
    assert second["job"]["id"] == first["job"]["id"]
    assert SQLiteTaskQueue(path).get(first["job"]["id"])["payload"] == {"topic": "agents"}


def test_claim_complete_and_worker_lease_enforcement(tmp_path):
    queue = make_queue(tmp_path)
    created = queue.enqueue("build", {"project": "GeoLink"})
    job_id = created["job"]["id"]

    claimed = queue.claim_next("worker-a", lease_seconds=30)
    assert claimed["id"] == job_id
    assert claimed["status"] == "running"
    assert claimed["attempts"] == 1
    assert queue.claim_next("worker-b") is None

    with pytest.raises(LeaseError):
        queue.complete(
            job_id, "worker-b", {"ok": True}, lease_token=claimed["lease_token"]
        )

    completed = queue.complete(
        job_id, "worker-a", {"ok": True}, lease_token=claimed["lease_token"]
    )
    assert completed["status"] == "completed"
    assert completed["result"] == {"ok": True}


def test_failed_job_can_be_retried_until_attempt_limit(tmp_path):
    queue = make_queue(tmp_path)
    created = queue.enqueue("test", {"suite": "offline"}, max_attempts=2)
    job_id = created["job"]["id"]

    first = queue.claim_next("worker-a")
    failed_once = queue.fail(
        job_id, "worker-a", "temporary provider error",
        lease_token=first["lease_token"],
    )
    assert failed_once["status"] == "queued"
    assert failed_once["attempts"] == 1

    second = queue.claim_next("worker-b")
    assert second["attempts"] == 2
    failed_twice = queue.fail(
        job_id, "worker-b", "persistent error",
        lease_token=second["lease_token"],
    )
    assert failed_twice["status"] == "failed"
    assert failed_twice["last_error"] == "persistent error"


def test_expired_lease_can_be_reclaimed(tmp_path):
    queue = make_queue(tmp_path)
    created = queue.enqueue("long-task", {"step": 1})
    job_id = created["job"]["id"]
    first_claim = queue.claim_next("worker-a", lease_seconds=1)

    # Move the lease into the past to make the test deterministic and fast.
    import sqlite3
    with sqlite3.connect(queue.database_path) as conn:
        conn.execute("UPDATE geolink_jobs SET lease_until=0 WHERE id=?", (job_id,))

    reclaimed = queue.claim_next("worker-b", lease_seconds=30)
    assert reclaimed["id"] == job_id
    assert reclaimed["lease_owner"] == "worker-b"
    assert reclaimed["attempts"] == 2

    with pytest.raises(LeaseError):
        queue.complete(
            job_id, "worker-a", {"stale": True},
            lease_token=first_claim["lease_token"],
        )


def test_payload_must_be_json_compatible_and_bounded(tmp_path):
    queue = SQLiteTaskQueue(str(tmp_path / "jobs.sqlite3"), max_payload_bytes=1024)
    with pytest.raises(ValueError):
        queue.enqueue("bad", {"value": object()})
    with pytest.raises(ValueError):
        queue.enqueue("large", {"value": "x" * 2000})



def test_claim_next_can_filter_supported_task_types(tmp_path):
    queue = make_queue(tmp_path)
    unsupported = queue.enqueue("deploy", {"target": "production"})
    supported = queue.enqueue("research", {"topic": "worker routing"})

    claimed = queue.claim_next("research-worker", task_types=("research",))

    assert claimed["id"] == supported["job"]["id"]
    assert queue.get(unsupported["job"]["id"])["status"] == "queued"


def test_non_retryable_failure_marks_job_failed_immediately(tmp_path):
    queue = make_queue(tmp_path)
    created = queue.enqueue("validate", {"request": "invalid"}, max_attempts=5)
    claimed = queue.claim_next("validator-1")
    failed = queue.fail(
        created["job"]["id"],
        "validator-1",
        "permanent validation failure",
        retryable=False,
        lease_token=claimed["lease_token"],
    )
    assert failed["status"] == "failed"
    assert failed["attempts"] == 1
    assert queue.claim_next("validator-2") is None


def test_fail_rejects_non_boolean_retryable_flag(tmp_path):
    queue = make_queue(tmp_path)
    created = queue.enqueue("validate", {"request": "invalid"})
    claimed = queue.claim_next("validator-1")
    with pytest.raises(ValueError, match="retryable must be a boolean"):
        queue.fail(
            created["job"]["id"], "validator-1", "bad flag",
            retryable="no", lease_token=claimed["lease_token"],
        )


def test_fencing_token_rejects_stale_same_worker_attempt(tmp_path):
    import sqlite3

    queue = make_queue(tmp_path)
    created = queue.enqueue("long-task", {"step": "fenced"})
    job_id = created["job"]["id"]

    first_claim = queue.claim_next("stable-worker", lease_seconds=30)
    assert first_claim["lease_token"]
    with sqlite3.connect(queue.database_path) as conn:
        conn.execute("UPDATE geolink_jobs SET lease_until=0 WHERE id=?", (job_id,))

    second_claim = queue.claim_next("stable-worker", lease_seconds=30)
    assert second_claim["lease_token"]
    assert second_claim["lease_token"] != first_claim["lease_token"]

    assert queue.heartbeat(
        job_id, "stable-worker", lease_token=first_claim["lease_token"]
    ) is False
    with pytest.raises(LeaseError):
        queue.complete(
            job_id, "stable-worker", {"stale": True},
            lease_token=first_claim["lease_token"],
        )

    completed = queue.complete(
        job_id, "stable-worker", {"current": True},
        lease_token=second_claim["lease_token"],
    )
    assert completed["status"] == "completed"
    assert completed["result"] == {"current": True}


def test_existing_queue_schema_migrates_fencing_token_column(tmp_path):
    import sqlite3

    path = str(tmp_path / "legacy-jobs.sqlite3")
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE geolink_jobs (
                id TEXT PRIMARY KEY,
                task_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL,
                available_at REAL NOT NULL,
                lease_owner TEXT,
                lease_until REAL,
                result_json TEXT,
                last_error TEXT,
                idempotency_key TEXT UNIQUE,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )

    SQLiteTaskQueue(path)
    with sqlite3.connect(path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(geolink_jobs)")}
    assert "lease_token" in columns


def test_lease_mutations_require_a_fencing_token(tmp_path):
    queue = make_queue(tmp_path)
    created = queue.enqueue("task", {"value": 1})
    claimed = queue.claim_next("worker")
    job_id = created["job"]["id"]

    with pytest.raises(LeaseError, match="fencing lease_token is required"):
        queue.heartbeat(job_id, "worker")
    with pytest.raises(LeaseError, match="fencing lease_token is required"):
        queue.complete(job_id, "worker", {"ok": True})
    with pytest.raises(LeaseError, match="fencing lease_token is required"):
        queue.fail(job_id, "worker", "no token")

    assert queue.complete(
        job_id, "worker", {"ok": True}, lease_token=claimed["lease_token"]
    )["status"] == "completed"


def test_sqlite_heartbeat_reads_time_after_acquiring_write_lock(tmp_path, monkeypatch):
    database_path = str(tmp_path / "heartbeat-lock-order.sqlite3")
    queue = SQLiteTaskQueue(database_path)
    created = queue.enqueue("lease.test", {"goal": "avoid lease regression"})
    claimed = queue.claim_next("heartbeat-worker", lease_seconds=60)
    job_id = created["job"]["id"]
    token = claimed["lease_token"]

    lock_connection = sqlite3.connect(database_path, timeout=10.0, isolation_level=None)
    lock_connection.execute("BEGIN IMMEDIATE")
    original_time = time.time
    time_was_read = threading.Event()

    def observed_time():
        time_was_read.set()
        return original_time()

    monkeypatch.setattr(task_queue.time, "time", observed_time)
    outcome = []
    heartbeat_thread = threading.Thread(
        target=lambda: outcome.append(
            queue.heartbeat(job_id, "heartbeat-worker", lease_seconds=60, lease_token=token)
        )
    )
    heartbeat_thread.start()

    # Old code reads time before waiting for the write lock; fixed code waits first.
    time_was_read.wait(timeout=0.25)
    newer_expiry = original_time() + 60
    lock_connection.execute(
        "UPDATE geolink_jobs SET lease_until=? WHERE id=?", (newer_expiry, job_id)
    )
    lock_connection.commit()
    lock_connection.close()
    heartbeat_thread.join(timeout=5)

    assert not heartbeat_thread.is_alive()
    assert outcome == [True]
    assert queue.get(job_id)["lease_until"] >= newer_expiry


@pytest.mark.parametrize("operation", ["complete", "fail"])
def test_sqlite_terminal_mutation_reads_clock_after_write_lock_and_rejects_expired_lease(
    tmp_path, monkeypatch, operation
):
    database_path = str(tmp_path / (operation + "-lock-order.sqlite3"))
    queue = SQLiteTaskQueue(database_path)
    created = queue.enqueue("terminal.test", {"operation": operation})
    claimed = queue.claim_next("terminal-worker", lease_seconds=60)
    job_id = created["job"]["id"]

    lock_connection = sqlite3.connect(database_path, timeout=10.0, isolation_level=None)
    lock_connection.execute("BEGIN IMMEDIATE")
    original_time = time.time
    clock_read = threading.Event()

    def observed_time():
        clock_read.set()
        return original_time()

    monkeypatch.setattr(task_queue.time, "time", observed_time)
    outcomes = []
    errors = []

    def mutate():
        try:
            if operation == "complete":
                outcomes.append(queue.complete(
                    job_id, "terminal-worker", {"late": True},
                    lease_token=claimed["lease_token"],
                ))
            else:
                outcomes.append(queue.fail(
                    job_id, "terminal-worker", "late failure",
                    retryable=True, lease_token=claimed["lease_token"],
                ))
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=mutate)
    worker.start()
    # A correct implementation cannot read time until it owns BEGIN IMMEDIATE.
    assert not clock_read.wait(timeout=0.25)

    lock_connection.execute(
        "UPDATE geolink_jobs SET lease_until=? WHERE id=?",
        (original_time() + 0.3, job_id),
    )
    time.sleep(0.4)
    lock_connection.commit()
    lock_connection.close()
    worker.join(timeout=5)

    assert not worker.is_alive()
    assert outcomes == []
    assert len(errors) == 1
    assert isinstance(errors[0], LeaseError)
    persisted = queue.get(job_id)
    assert persisted["status"] == "running"
    assert persisted["lease_until"] < original_time()


def test_release_claim_defers_before_execution_without_spending_attempt(tmp_path):
    queue = make_queue(tmp_path)
    created = queue.enqueue("workforce.task", {"task_request": {"task_id": "task-1"}})
    claim = queue.claim_next("worker-a", lease_seconds=30)
    released = queue.release_claim(
        created["job"]["id"], "worker-a",
        lease_token=claim["lease_token"],
        retry_delay_seconds=0,
        reason="workforce_readiness_blocked:approval_missing",
    )
    assert released["status"] == "queued"
    assert released["attempts"] == 0
    assert released["lease_owner"] is None
    assert released["lease_token"] is None
    assert released["last_error"] == "workforce_readiness_blocked:approval_missing"
    assert queue.claim_next("worker-b", lease_seconds=30)["id"] == created["job"]["id"]


def test_release_claim_rejects_stale_fencing_token(tmp_path):
    queue = make_queue(tmp_path)
    created = queue.enqueue("workforce.task", {"task_request": {"task_id": "task-2"}})
    first = queue.claim_next("worker-a", lease_seconds=30)
    with sqlite3.connect(queue.database_path) as connection:
        connection.execute("UPDATE geolink_jobs SET lease_until=0 WHERE id=?", (created["job"]["id"],))
    second = queue.claim_next("worker-a", lease_seconds=30)
    with pytest.raises(LeaseError):
        queue.release_claim(
            created["job"]["id"], "worker-a",
            lease_token=first["lease_token"],
            retry_delay_seconds=0,
            reason="stale",
        )
    assert queue.get(created["job"]["id"])["lease_token"] == second["lease_token"]
