import sqlite3
import threading
import time

import pytest

from task_queue import LeaseError, SQLiteTaskQueue
from worker_runtime import WorkerContext, WorkerDefinition, WorkerDispatcher, WorkerRegistry


def make_queue(tmp_path):
    return SQLiteTaskQueue(str(tmp_path / "worker-jobs.sqlite3"))


def test_registry_rejects_duplicate_worker_and_task_routes():
    registry = WorkerRegistry()
    definition = WorkerDefinition("researcher-1", "Researcher", "researcher", ("research",))
    registry.register(definition, lambda payload, context: {"ok": True})
    with pytest.raises(ValueError, match="already registered"):
        registry.register(definition, lambda payload, context: {"ok": True})
    with pytest.raises(ValueError, match="already has a registered worker"):
        registry.register(
            WorkerDefinition("researcher-2", "Other", "researcher", ("research",)),
            lambda payload, context: {"ok": True},
        )


def test_registry_requires_trusted_callable_and_valid_definition():
    registry = WorkerRegistry()
    with pytest.raises(TypeError, match="trusted callable"):
        registry.register(
            WorkerDefinition("planner-1", "Planner", "planner", ("plan",)),
            None,
        )
    with pytest.raises(ValueError, match="unsupported worker role"):
        registry.register(
            WorkerDefinition("planner-1", "Planner", "root", ("plan",)),
            lambda payload, context: {},
        )


def test_dispatcher_executes_only_registered_handler_and_completes_job(tmp_path):
    queue = make_queue(tmp_path)
    registry = WorkerRegistry()
    calls = []

    def handler(payload, context):
        calls.append((payload, context.definition.worker_id))
        assert context.heartbeat(30) is True
        return {"summary": f"done: {payload['goal']}"}

    registry.register(
        WorkerDefinition(
            "researcher-1", "Research worker", "researcher",
            ("research",), ("web-research",), "mock",
        ),
        handler,
    )
    queue.enqueue("research", {"goal": "inspect architecture"})
    queue.enqueue("unregistered.task", {"goal": "must remain queued"})

    result = WorkerDispatcher(queue, registry).dispatch_once("runtime-a")

    assert result["status"] == "completed"
    assert result["job"]["result"] == {"summary": "done: inspect architecture"}
    assert calls == [({"goal": "inspect architecture"}, "researcher-1")]
    assert queue.list_jobs()[0]["status"] == "queued"


def test_dispatcher_does_not_execute_generated_payload_code(tmp_path):
    queue = make_queue(tmp_path)
    registry = WorkerRegistry()
    calls = []
    registry.register(
        WorkerDefinition("reviewer-1", "Reviewer", "reviewer", ("review",)),
        lambda payload, context: calls.append(payload) or {"reviewed": True},
    )
    queue.enqueue("review", {"code": "__import__('os').system('touch unsafe')"})
    result = WorkerDispatcher(queue, registry).dispatch_once("runtime-b")
    assert result["status"] == "completed"
    assert calls[0]["code"].startswith("__import__")
    # The payload is ordinary data; it is never evaluated by the dispatcher.


def test_dispatcher_retries_handler_failure(tmp_path):
    queue = make_queue(tmp_path)
    registry = WorkerRegistry()

    def broken(payload, context):
        raise RuntimeError("temporary failure")

    registry.register(
        WorkerDefinition("tester-1", "Tester", "tester", ("test",)),
        broken,
    )
    created = queue.enqueue("test", {"suite": "offline"}, max_attempts=2)
    dispatcher = WorkerDispatcher(queue, registry)
    first = dispatcher.dispatch_once("runtime-c")
    assert first["status"] == "queued"
    assert first["error"].startswith("RuntimeError:")
    second = dispatcher.dispatch_once("runtime-d")
    assert second["status"] == "failed"
    assert queue.get(created["job"]["id"])["status"] == "failed"


def test_dispatcher_with_empty_registry_does_not_claim_jobs(tmp_path):
    queue = make_queue(tmp_path)
    created = queue.enqueue("research", {"goal": "keep waiting"})
    result = WorkerDispatcher(queue, WorkerRegistry()).dispatch_once("runtime-e")
    assert result == {"status": "idle", "reason": "no_registered_workers"}
    assert queue.get(created["job"]["id"])["status"] == "queued"



@pytest.mark.parametrize(
    "definition",
    [
        WorkerDefinition(None, "Planner", "planner", ("plan",)),
        WorkerDefinition("planner-2", None, "planner", ("plan",)),
        WorkerDefinition("planner-3", "Planner", [], ("plan",)),
        WorkerDefinition("planner-4", "Planner", "planner", ("plan", {"bad": "type"})),
        WorkerDefinition("planner-5", "Planner", "planner", ("plan", "plan")),
    ],
)
def test_registry_rejects_malformed_definition_fields(definition):
    registry = WorkerRegistry()
    with pytest.raises((TypeError, ValueError)):
        registry.register(definition, lambda payload, context: {})



def test_dispatcher_redacts_secrets_from_worker_errors(tmp_path):
    queue = make_queue(tmp_path)
    registry = WorkerRegistry()

    def failing_handler(payload, context):
        raise RuntimeError("provider api_key=very-secret-value rejected")

    registry.register(
        WorkerDefinition("researcher-9", "Researcher", "researcher", ("research.secret",)),
        failing_handler,
    )
    queue.enqueue("research.secret", {"topic": "redaction"})
    result = WorkerDispatcher(queue, registry).dispatch_once("runtime-secret")

    assert result["status"] == "queued"
    assert "very-secret-value" not in result["error"]
    assert "api_key=[REDACTED]" in result["error"]
    assert "very-secret-value" not in result["job"]["last_error"]


def test_dispatcher_does_not_retry_explicit_permanent_worker_errors(tmp_path):
    queue = make_queue(tmp_path)

    class PermanentFailure(Exception):
        retryable = False

    def invalid_request(payload, context):
        raise PermanentFailure("task.invalid_request")

    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition("validator-1", "Validator", "tester", ("validate",)),
        invalid_request,
    )
    created = queue.enqueue("validate", {"bad": True}, max_attempts=5)
    result = WorkerDispatcher(queue, registry).dispatch_once("runtime-validator")

    assert result["status"] == "failed"
    assert queue.get(created["job"]["id"])["attempts"] == 1
    assert queue.claim_next("runtime-validator-2") is None



def test_dispatcher_renews_lease_automatically_for_long_running_handler(tmp_path):
    queue = make_queue(tmp_path)
    registry = WorkerRegistry()

    def slow_handler(payload, context):
        # Longer than the minimum one-second lease. The dispatcher must renew it
        # without requiring every handler to implement its own heartbeat loop.
        time.sleep(1.35)
        return {"finished": True}

    registry.register(
        WorkerDefinition("long-worker", "Long worker", "general", ("long.task",)),
        slow_handler,
    )
    created = queue.enqueue("long.task", {"goal": "run beyond initial lease"})
    result = WorkerDispatcher(queue, registry).dispatch_once(
        "long-runtime", lease_seconds=1
    )

    assert result["status"] == "completed"
    assert result["job"]["id"] == created["job"]["id"]
    assert result["job"]["result"] == {"finished": True}


def test_dispatcher_signals_lost_lease_and_fences_stale_handler(tmp_path):
    queue = make_queue(tmp_path)
    registry = WorkerRegistry()
    handler_started = threading.Event()
    first_tokens = []

    def cooperative_handler(payload, context):
        first_tokens.append(context.lease_token)
        handler_started.set()
        while not context.lease_lost.wait(0.01):
            pass
        context.ensure_lease()
        return {"stale": True}

    registry.register(
        WorkerDefinition("fenced-worker", "Fenced worker", "general", ("fenced.task",)),
        cooperative_handler,
    )
    created = queue.enqueue("fenced.task", {"goal": "cooperative cancellation"})
    dispatcher = WorkerDispatcher(queue, registry)
    outcomes = []
    thread = threading.Thread(
        target=lambda: outcomes.append(
            dispatcher.dispatch_once("stable-runtime", lease_seconds=1)
        )
    )
    thread.start()
    assert handler_started.wait(timeout=2)

    with sqlite3.connect(queue.database_path) as conn:
        conn.execute(
            "UPDATE geolink_jobs SET lease_until=0 WHERE id=?",
            (created["job"]["id"],),
        )

    # The same runtime ID can reclaim the job, but receives a different fencing token.
    second_claim = queue.claim_next("stable-runtime", lease_seconds=30)
    assert second_claim is not None
    assert second_claim["lease_token"] != first_tokens[0]

    thread.join(timeout=3)
    assert not thread.is_alive()
    assert outcomes[0]["status"] == "lease_lost"

    completed = queue.complete(
        created["job"]["id"],
        "stable-runtime",
        {"second_attempt": True},
        lease_token=second_claim["lease_token"],
    )
    assert completed["status"] == "completed"
    assert completed["result"] == {"second_attempt": True}


@pytest.mark.parametrize(
    "invalid_result",
    [None, [], "not-an-object", {"non_finite": float("nan")}, {"not_json": object()}],
)
def test_dispatcher_rejects_non_json_object_results_without_retry(tmp_path, invalid_result):
    queue = make_queue(tmp_path)
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition("invalid-result-worker", "Invalid result worker", "general", ("result.task",)),
        lambda payload, context: invalid_result,
    )
    created = queue.enqueue("result.task", {"goal": "persist only valid result objects"})
    result = WorkerDispatcher(queue, registry).dispatch_once("invalid-result-runtime")

    assert result["status"] == "failed"
    assert result["error"].startswith("WorkerResultValidationError:")
    persisted = queue.get(created["job"]["id"])
    assert persisted["status"] == "failed"
    assert persisted["result"] is None
    assert persisted["attempts"] == 1


def test_dispatcher_persists_valid_json_object_results(tmp_path):
    queue = make_queue(tmp_path)
    registry = WorkerRegistry()
    expected = {"status": "completed", "evidence": {"tests_passed": 4}}
    registry.register(
        WorkerDefinition("valid-result-worker", "Valid result worker", "general", ("result.task",)),
        lambda payload, context: expected,
    )
    created = queue.enqueue("result.task", {"goal": "persist a structured result"})
    result = WorkerDispatcher(queue, registry).dispatch_once("valid-result-runtime")

    assert result["status"] == "completed"
    assert queue.get(created["job"]["id"])["result"] == expected



def test_dispatcher_confirms_live_lease_before_invoking_handler(tmp_path, monkeypatch):
    queue = make_queue(tmp_path)
    registry = WorkerRegistry()
    heartbeat_calls = []
    original_heartbeat = queue.heartbeat

    def tracked_heartbeat(*args, **kwargs):
        heartbeat_calls.append((args, kwargs))
        return original_heartbeat(*args, **kwargs)

    monkeypatch.setattr(queue, "heartbeat", tracked_heartbeat)
    handler_calls = []

    def handler(payload, context):
        assert heartbeat_calls, "handler ran before synchronous lease confirmation"
        handler_calls.append(payload)
        return {"ok": True}

    registry.register(
        WorkerDefinition("preflight-worker", "Preflight worker", "tester", ("preflight.task",)),
        handler,
    )
    queue.enqueue("preflight.task", {"goal": "confirm ownership first"})
    result = WorkerDispatcher(queue, registry).dispatch_once("preflight-runtime")

    assert result["status"] == "completed"
    assert len(heartbeat_calls) >= 1
    assert handler_calls == [{"goal": "confirm ownership first"}]


@pytest.mark.parametrize("heartbeat_result", [False, OSError("queue unavailable")])
def test_dispatcher_never_invokes_handler_when_preflight_lease_fails(
    tmp_path, monkeypatch, heartbeat_result
):
    queue = make_queue(tmp_path)
    registry = WorkerRegistry()
    handler_calls = []
    registry.register(
        WorkerDefinition("preflight-fail-worker", "Preflight fail worker", "tester", ("preflight.fail",)),
        lambda payload, context: handler_calls.append(payload) or {"unsafe": True},
    )
    created = queue.enqueue("preflight.fail", {"goal": "must not start"})

    def fail_heartbeat(*args, **kwargs):
        if isinstance(heartbeat_result, Exception):
            raise heartbeat_result
        return heartbeat_result

    monkeypatch.setattr(queue, "heartbeat", fail_heartbeat)
    result = WorkerDispatcher(queue, registry).dispatch_once("preflight-fail-runtime")

    assert result["status"] == "lease_lost"
    assert result["job_id"] == created["job"]["id"]
    assert handler_calls == []
    assert queue.get(created["job"]["id"])["status"] == "running"


def test_worker_context_ensure_lease_synchronously_renews_fenced_lease():
    renewed_for = []
    context = WorkerContext(
        job_id="job-lease-check", runtime_worker_id="runtime-lease-check",
        definition=WorkerDefinition("lease-checker", "Lease checker", "tester", ("lease.check",)),
        lease_token="fenced-token", lease_lost=threading.Event(),
        heartbeat=lambda seconds: renewed_for.append(seconds) or True,
        lease_seconds=23.0,
    )

    context.ensure_lease()

    assert renewed_for == [23.0]
    assert not context.lease_lost.is_set()


@pytest.mark.parametrize("heartbeat", [
    lambda seconds: False,
    lambda seconds: (_ for _ in ()).throw(OSError("queue unavailable")),
])
def test_worker_context_ensure_lease_fails_closed_when_renewal_fails(heartbeat):
    context = WorkerContext(
        job_id="job-lease-lost", runtime_worker_id="runtime-lease-lost",
        definition=WorkerDefinition("lease-checker", "Lease checker", "tester", ("lease.check",)),
        lease_token="stale-token", lease_lost=threading.Event(),
        heartbeat=heartbeat, lease_seconds=5.0,
    )

    with pytest.raises(LeaseError, match="worker lease"):
        context.ensure_lease()

    assert context.lease_lost.is_set()


def test_dispatcher_confirms_lease_before_invoking_handler(tmp_path, monkeypatch):
    queue = make_queue(tmp_path)
    registry = WorkerRegistry()
    heartbeat_calls = []
    original_heartbeat = queue.heartbeat

    def tracked_heartbeat(*args, **kwargs):
        heartbeat_calls.append((args, kwargs))
        return original_heartbeat(*args, **kwargs)

    monkeypatch.setattr(queue, "heartbeat", tracked_heartbeat)
    handler_calls = []

    def handler(payload, context):
        assert heartbeat_calls, "handler ran before synchronous lease confirmation"
        handler_calls.append(payload)
        return {"ok": True}

    registry.register(
        WorkerDefinition("preflight-worker", "Preflight worker", "tester", ("preflight.task",)),
        handler,
    )
    queue.enqueue("preflight.task", {"goal": "confirm ownership first"})

    result = WorkerDispatcher(queue, registry).dispatch_once("preflight-runtime")

    assert result["status"] == "completed"
    assert len(heartbeat_calls) >= 1
    assert handler_calls == [{"goal": "confirm ownership first"}]


@pytest.mark.parametrize("heartbeat_result", [
    False,
    OSError("queue unavailable"),
])
def test_dispatcher_does_not_invoke_handler_when_preflight_lease_fails(
    tmp_path, monkeypatch, heartbeat_result
):
    queue = make_queue(tmp_path)
    registry = WorkerRegistry()
    handler_calls = []
    registry.register(
        WorkerDefinition("preflight-fail-worker", "Preflight fail worker", "tester", ("preflight.fail",)),
        lambda payload, context: handler_calls.append(payload) or {"unsafe": True},
    )
    created = queue.enqueue("preflight.fail", {"goal": "must not start"})

    def fail_heartbeat(*args, **kwargs):
        if isinstance(heartbeat_result, Exception):
            raise heartbeat_result
        return heartbeat_result

    monkeypatch.setattr(queue, "heartbeat", fail_heartbeat)
    result = WorkerDispatcher(queue, registry).dispatch_once("preflight-fail-runtime")

    assert result["status"] == "lease_lost"
    assert result["job_id"] == created["job"]["id"]
    assert handler_calls == []
    assert queue.get(created["job"]["id"])["status"] == "running"
