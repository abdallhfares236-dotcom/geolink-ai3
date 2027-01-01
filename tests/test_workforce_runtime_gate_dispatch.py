import pytest

from task_queue import SQLiteTaskQueue
from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry


def _registry(handler):
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition(
            worker_id="specialist-1",
            name="Proposal-bound specialist",
            role="coder",
            task_types=("ai.task.approved.openrouter",),
            model_provider="openrouter",
            workforce_proposal_id="proposal-123",
        ),
        handler,
    )
    return registry


class _Gate:
    def __init__(self, status, blockers=()):
        self.status = status
        self.blockers = list(blockers)
        self.calls = []

    def assess(self, **kwargs):
        self.calls.append(kwargs)
        return {"status": self.status, "blockers": self.blockers}


def test_proposal_bound_worker_cannot_start_without_runtime_readiness_gate(tmp_path):
    queue = SQLiteTaskQueue(str(tmp_path / "missing-gate.sqlite3"))
    registry = _registry(lambda payload, context: {"ok": True})
    with pytest.raises(ValueError, match="authoritative workforce readiness gate"):
        WorkerDispatcher(queue, registry)


def test_blocked_workforce_gate_releases_fenced_claim_without_consuming_attempt(tmp_path):
    queue = SQLiteTaskQueue(str(tmp_path / "blocked-gate.sqlite3"))
    called = []
    registry = _registry(lambda payload, context: called.append(payload) or {"ok": True})
    gate = _Gate("blocked", ["workforce_lifecycle_not_staging_approved"])
    queued = queue.enqueue(
        "ai.task.approved.openrouter",
        {"task_request": {"task_id": "exact-task-123", "model_name": "model:free"}},
    )

    result = WorkerDispatcher(queue, registry, readiness_gate=gate).dispatch_once("runtime-worker")
    persisted = queue.get(queued["job"]["id"])

    assert result["status"] == "idle"
    assert result["reason"] == "workforce_readiness_blocked"
    assert result["readiness"]["status"] == "blocked"
    assert called == []
    assert persisted["status"] == "queued"
    assert persisted["attempts"] == 0
    assert persisted["lease_owner"] is None
    assert persisted["lease_token"] is None
    assert persisted["last_error"] == "workforce_readiness_blocked:workforce_lifecycle_not_staging_approved"
    assert gate.calls == [{
        "worker_id": "specialist-1",
        "task_id": "exact-task-123",
        "task_type": "ai.task.approved.openrouter",
        "proposal_id": "proposal-123",
    }]


def test_ready_workforce_gate_allows_handler_only_after_exact_readiness(tmp_path):
    queue = SQLiteTaskQueue(str(tmp_path / "ready-gate.sqlite3"))
    called = []
    registry = _registry(lambda payload, context: called.append(payload) or {"completed": True})
    gate = _Gate("ready")
    queued = queue.enqueue(
        "ai.task.approved.openrouter",
        {"task_request": {"task_id": "exact-task-456", "model_name": "model:free"}},
    )

    result = WorkerDispatcher(queue, registry, readiness_gate=gate).dispatch_once("runtime-worker")

    assert result["status"] == "completed"
    assert result["job"]["id"] == queued["job"]["id"]
    assert result["job"]["result"] == {"completed": True}
    assert called == [{"task_request": {"task_id": "exact-task-456", "model_name": "model:free"}}]
    assert gate.calls[0]["task_id"] == "exact-task-456"
