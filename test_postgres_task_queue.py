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
    admin = create_engine(url, future=True)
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
