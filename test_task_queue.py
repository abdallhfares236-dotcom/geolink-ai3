import pytest

from task_queue import LeaseError, SQLiteTaskQueue, TaskQueueError


def make_queue(tmp_path):
    return SQLiteTaskQueue(str(tmp_path / "jobs.sqlite3"))


def test_enqueue_is_persistent_and_idempotent(tmp_path):
    path = str(tmp_path / "jobs.sqlite3")
    queue = SQLiteTaskQueue(path)
    first = queue.enqueue("research", {"topic": "agents"}, idempotency_key="req-1")
    second = queue.enqueue("research", {"topic": "agents"}, idempotency_key="req-1")

    assert first["created"] is True
    assert second["created"] is False
    assert second["job"]["id"] == first["job"]["id"]
    with pytest.raises(TaskQueueError):
        queue.enqueue("research", {"topic": "different"}, idempotency_key="req-1")
    with pytest.raises(TaskQueueError):
        queue.enqueue("different-task", {"topic": "agents"}, idempotency_key="req-1")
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



def test_explicit_model_name_survives_queue_retry_and_recovery(tmp_path):
    from ai_task_protocol import TaskRequest, validate_task_request

    queue = SQLiteTaskQueue(str(tmp_path / "model-route-retry.sqlite3"))
    request = TaskRequest(
        task_id="task-model-retry", task_type="ai.task",
        objective="Retry with the same selected model",
        preferred_provider="mock", model_name="local-specialist-v2",
        idempotency_key="task-model-retry",
    )
    queued = queue.enqueue("ai.task", {"task_request": request.to_dict()},
                           idempotency_key="task-model-retry")
    first = queue.claim_next("worker-a", task_types=("ai.task",))
    assert first["id"] == queued["job"]["id"]
    assert validate_task_request(first["payload"]["task_request"]).model_name == "local-specialist-v2"
    queue.fail(first["id"], "worker-a", "temporary worker interruption",
               retryable=True, lease_token=first["lease_token"])
    recovered = queue.claim_next("worker-b", task_types=("ai.task",))
    assert recovered is not None
    restored = validate_task_request(recovered["payload"]["task_request"])
    assert restored.model_name == "local-specialist-v2"
    assert restored.preferred_provider == "mock"
    assert recovered["attempts"] == 2
