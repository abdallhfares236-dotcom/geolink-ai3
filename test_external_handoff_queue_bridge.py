from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import threading

import pytest

from external_handoff_queue_bridge import (
    ExternalHandoffAuthorizationError,
    ExternalHandoffQueueBridge,
)
from external_handoff_store import ExternalHandoffStore, HandoffConflict
from external_task_protocol import ExternalTaskEnvelope
from ai_task_protocol import TaskRequest
from task_queue import SQLiteTaskQueue


def make_envelope(*, suffix="one"):
    request = TaskRequest(
        task_id=f"task-{suffix}",
        task_type="research.task",
        objective="Research a public technical topic",
        idempotency_key=f"request-{suffix}",
        project_id="project-alpha",
    )
    return ExternalTaskEnvelope(
        correlation_id=f"corr-{suffix}",
        idempotency_key=f"handoff-{suffix}",
        actor_id="external-actor",
        created_at=datetime.now(timezone.utc).isoformat(),
        request=request,
    )


def make_bridge(tmp_path, *, authenticate=lambda actor: True, authorize=lambda actor, task: True,
                route_task_type=lambda task_type: "ai.task",
                store_type=ExternalHandoffStore, queue_type=SQLiteTaskQueue):
    store = store_type(str(tmp_path / "handoffs.sqlite3"))
    queue = queue_type(str(tmp_path / "queue.sqlite3"))
    bridge = ExternalHandoffQueueBridge(
        store, queue, authenticate=authenticate, authorize=authorize,
        route_task_type=route_task_type,
    )
    return bridge, store, queue


def test_submit_authenticates_authorizes_and_enqueues_once(tmp_path):
    calls = {"auth": 0, "authorize": 0}

    def authenticate(actor):
        calls["auth"] += 1
        return actor == "external-actor"

    def authorize(actor, task):
        calls["authorize"] += 1
        return actor == "external-actor" and task.project_id == "project-alpha"

    bridge, store, queue = make_bridge(
        tmp_path, authenticate=authenticate, authorize=authorize
    )
    result = bridge.submit(make_envelope(), authenticated_actor_id="external-actor")

    assert result["ok"] is True
    assert result["enqueued"] is True
    assert result["handoff"]["state"] == "dispatched"
    assert result["job"]["task_type"] == "ai.task"
    assert result["job"]["payload"]["task_request"]["task_id"] == "task-one"
    assert result["job"]["payload"]["external_handoff"]["correlation_id"] == "corr-one"
    assert calls == {"auth": 1, "authorize": 1}
    assert [event["to_state"] for event in store.list_events("corr-one")] == [
        "received", "authorized", "dispatched"
    ]
    assert len(queue.list_jobs()) == 1



def test_envelope_actor_must_match_trusted_transport_identity(tmp_path):
    bridge, store, queue = make_bridge(tmp_path)

    with pytest.raises(ExternalHandoffAuthorizationError, match="does not match"):
        bridge.submit(make_envelope(), authenticated_actor_id="attacker")

    assert queue.list_jobs() == []
    with pytest.raises(Exception, match="was not found"):
        store.get("corr-one")



def test_unregistered_or_unsafe_worker_route_fails_closed(tmp_path):
    bridge, store, queue = make_bridge(
        tmp_path, route_task_type=lambda task_type: "../untrusted"
    )

    with pytest.raises(ValueError, match="safe registered queue task type"):
        bridge.submit(make_envelope(), authenticated_actor_id="external-actor")

    assert store.get("corr-one")["state"] == "authorized"
    assert queue.list_jobs() == []


def test_duplicate_submit_does_not_create_another_job(tmp_path):
    bridge, store, queue = make_bridge(tmp_path)
    envelope = make_envelope()
    first = bridge.submit(envelope, authenticated_actor_id="external-actor")
    second = bridge.submit(envelope, authenticated_actor_id="external-actor")

    assert first["enqueued"] is True
    assert second["enqueued"] is False
    assert second["handoff"]["state"] == "dispatched"
    assert second["job"]["id"] == first["job"]["id"]
    assert second["job"]["status"] == "queued"
    assert len(queue.list_jobs()) == 1


def test_duplicate_submit_returns_original_job_while_worker_is_running(tmp_path):
    bridge, store, queue = make_bridge(tmp_path)
    envelope = make_envelope()
    first = bridge.submit(envelope, authenticated_actor_id="external-actor")
    claimed = queue.claim_next("replay-test-worker")

    replay = bridge.submit(envelope, authenticated_actor_id="external-actor")

    assert replay["enqueued"] is False
    assert replay["job"]["id"] == first["job"]["id"] == claimed["id"]
    assert replay["job"]["status"] == "running"
    assert len(queue.list_jobs()) == 1


def test_dispatched_duplicate_fails_closed_if_original_queue_job_is_missing(tmp_path):
    bridge, store, queue = make_bridge(tmp_path)
    envelope = make_envelope()
    first = bridge.submit(envelope, authenticated_actor_id="external-actor")
    assert first["handoff"]["state"] == "dispatched"

    queue.get_by_idempotency_key = lambda key: None

    with pytest.raises(HandoffConflict, match="manual reconciliation is required"):
        bridge.submit(envelope, authenticated_actor_id="external-actor")

    assert len(queue.list_jobs()) == 1


def test_dispatched_duplicate_rechecks_authorization(tmp_path):
    access = {"allowed": True}
    bridge, store, queue = make_bridge(
        tmp_path, authorize=lambda actor, task: access["allowed"]
    )
    envelope = make_envelope()
    bridge.submit(envelope, authenticated_actor_id="external-actor")
    access["allowed"] = False

    with pytest.raises(ExternalHandoffAuthorizationError, match="no longer valid"):
        bridge.submit(envelope, authenticated_actor_id="external-actor")

    assert store.get("corr-one")["state"] == "dispatched"
    assert len(queue.list_jobs()) == 1


def test_authentication_denial_blocks_handoff_without_queueing(tmp_path):
    bridge, store, queue = make_bridge(tmp_path, authenticate=lambda actor: False)

    with pytest.raises(ExternalHandoffAuthorizationError, match="authentication denied"):
        bridge.submit(make_envelope(), authenticated_actor_id="external-actor")

    with pytest.raises(Exception, match="not found"):
        store.get("corr-one")
    assert queue.list_jobs() == []


def test_task_authorization_denial_blocks_handoff_without_queueing(tmp_path):
    bridge, store, queue = make_bridge(tmp_path, authorize=lambda actor, task: False)

    with pytest.raises(ExternalHandoffAuthorizationError, match="authorization denied"):
        bridge.submit(make_envelope(), authenticated_actor_id="external-actor")

    assert store.get("corr-one")["state"] == "blocked"
    assert queue.list_jobs() == []


def test_authorized_handoff_can_retry_after_temporary_queue_failure(tmp_path):
    class FlakyQueue(SQLiteTaskQueue):
        def __init__(self, path):
            super().__init__(path)
            self.fail_once = True

        def enqueue(self, *args, **kwargs):
            if self.fail_once:
                self.fail_once = False
                raise RuntimeError("temporary queue outage")
            return super().enqueue(*args, **kwargs)

    bridge, store, queue = make_bridge(tmp_path, queue_type=FlakyQueue)
    envelope = make_envelope()

    with pytest.raises(RuntimeError, match="temporary queue outage"):
        bridge.submit(envelope, authenticated_actor_id="external-actor")
    assert store.get("corr-one")["state"] == "authorized"
    assert queue.list_jobs() == []

    result = bridge.submit(envelope, authenticated_actor_id="external-actor")
    assert result["handoff"]["state"] == "dispatched"
    assert result["enqueued"] is True
    assert len(queue.list_jobs()) == 1


def test_retry_recovers_enqueue_committed_before_handoff_transition(tmp_path):
    class FlakyStore(ExternalHandoffStore):
        def __init__(self, path):
            super().__init__(path)
            self.fail_dispatch_transition = True

        def transition(self, correlation_id, **kwargs):
            if kwargs.get("to_state") == "dispatched" and self.fail_dispatch_transition:
                self.fail_dispatch_transition = False
                raise RuntimeError("simulated crash after queue commit")
            return super().transition(correlation_id, **kwargs)

    bridge, store, queue = make_bridge(tmp_path, store_type=FlakyStore)
    envelope = make_envelope()

    with pytest.raises(RuntimeError, match="simulated crash"):
        bridge.submit(envelope, authenticated_actor_id="external-actor")
    assert store.get("corr-one")["state"] == "authorized"
    assert len(queue.list_jobs()) == 1

    result = bridge.submit(envelope, authenticated_actor_id="external-actor")
    assert result["handoff"]["state"] == "dispatched"
    assert result["enqueued"] is False
    assert len(queue.list_jobs()) == 1



def test_refresh_status_tracks_worker_running_and_completion(tmp_path):
    bridge, store, queue = make_bridge(tmp_path)
    envelope = make_envelope()
    bridge.submit(envelope, authenticated_actor_id="external-actor")

    claimed = queue.claim_next("worker-alpha")
    assert claimed is not None
    running = bridge.refresh_status(
        envelope, authenticated_actor_id="external-actor"
    )
    assert running["handoff"]["state"] == "running"

    queue.complete(
        claimed["id"], "worker-alpha",
        {"status": "completed", "summary": "Task finished"},
        lease_token=claimed["lease_token"],
    )
    completed = bridge.refresh_status(
        envelope, authenticated_actor_id="external-actor"
    )
    assert completed["handoff"]["state"] == "completed"
    assert [event["to_state"] for event in store.list_events("corr-one")] == [
        "received", "authorized", "dispatched", "running", "completed"
    ]


def test_refresh_status_can_record_fast_completion_without_observing_running(tmp_path):
    bridge, store, queue = make_bridge(tmp_path)
    envelope = make_envelope()
    bridge.submit(envelope, authenticated_actor_id="external-actor")
    claimed = queue.claim_next("worker-fast")
    queue.complete(
        claimed["id"], "worker-fast",
        {"status": "completed", "summary": "Fast task"},
        lease_token=claimed["lease_token"],
    )

    result = bridge.refresh_status(
        envelope, authenticated_actor_id="external-actor"
    )
    assert result["handoff"]["state"] == "completed"
    assert [event["to_state"] for event in store.list_events("corr-one")] == [
        "received", "authorized", "dispatched", "completed"
    ]


def test_refresh_status_requires_authenticated_and_authorized_actor(tmp_path):
    bridge, store, queue = make_bridge(tmp_path)
    envelope = make_envelope()
    bridge.submit(envelope, authenticated_actor_id="external-actor")

    with pytest.raises(Exception, match="does not match"):
        bridge.refresh_status(envelope, authenticated_actor_id="forged-actor")

    denied, _, _ = make_bridge(
        tmp_path / "denied", authorize=lambda actor, task: False
    )
    with pytest.raises(Exception, match="status access is not authorized"):
        denied.refresh_status(envelope, authenticated_actor_id="external-actor")



def test_refresh_status_recovers_journal_after_queue_commit_crash(tmp_path):
    class FlakyStore(ExternalHandoffStore):
        def __init__(self, path):
            super().__init__(path)
            self.fail_dispatch_transition = True

        def transition(self, correlation_id, **kwargs):
            if kwargs.get("to_state") == "dispatched" and self.fail_dispatch_transition:
                self.fail_dispatch_transition = False
                raise RuntimeError("simulated journal outage")
            return super().transition(correlation_id, **kwargs)

    bridge, store, queue = make_bridge(tmp_path, store_type=FlakyStore)
    envelope = make_envelope()
    with pytest.raises(RuntimeError, match="journal outage"):
        bridge.submit(envelope, authenticated_actor_id="external-actor")

    assert store.get("corr-one")["state"] == "authorized"
    assert len(queue.list_jobs()) == 1

    result = bridge.refresh_status(
        envelope, authenticated_actor_id="external-actor"
    )
    assert result["handoff"]["state"] == "dispatched"
    assert result["job"]["status"] == "queued"
    assert len(queue.list_jobs()) == 1



def test_queue_idempotency_collision_with_different_payload_is_rejected(tmp_path):
    bridge, store, queue = make_bridge(tmp_path)
    envelope = make_envelope()
    queue.enqueue(
        "ai.task",
        {"task_request": {"task_id": "different-task"}},
        idempotency_key="handoff:handoff-one",
    )

    with pytest.raises(HandoffConflict, match="conflicts with existing task content"):
        bridge.submit(envelope, authenticated_actor_id="external-actor")

    assert store.get("corr-one")["state"] == "authorized"
    assert len(queue.list_jobs()) == 1


def test_idempotency_collision_is_rejected(tmp_path):
    bridge, store, queue = make_bridge(tmp_path)
    bridge.submit(make_envelope(), authenticated_actor_id="external-actor")
    changed = ExternalTaskEnvelope(
        correlation_id="corr-two",
        idempotency_key="handoff-one",
        actor_id="external-actor",
        created_at=datetime.now(timezone.utc).isoformat(),
        request=TaskRequest(
            task_id="task-two",
            task_type="research.task",
            objective="Different objective",
            idempotency_key="request-two",
            project_id="project-alpha",
        ),
    )

    with pytest.raises(Exception, match="reused with different request content"):
        bridge.submit(changed, authenticated_actor_id="external-actor")
    assert len(queue.list_jobs()) == 1


def test_concurrent_duplicate_submissions_converge_on_one_queue_job(tmp_path):
    barrier = threading.Barrier(2)
    calls = {"count": 0}
    lock = threading.Lock()

    def authorize(actor, task):
        with lock:
            calls["count"] += 1
            current = calls["count"]
        if current <= 2:
            barrier.wait(timeout=3)
        return actor == "external-actor" and task.project_id == "project-alpha"

    bridge, store, queue = make_bridge(tmp_path, authorize=authorize)
    envelope = make_envelope()

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(
            lambda _: bridge.submit(envelope, authenticated_actor_id="external-actor"),
            range(2),
        ))

    assert all(result["ok"] for result in results)
    assert sum(bool(result["enqueued"]) for result in results) == 1
    assert results[0]["job"]["id"] == results[1]["job"]["id"]
    assert len(queue.list_jobs()) == 1
    assert store.get("corr-one")["state"] == "dispatched"
