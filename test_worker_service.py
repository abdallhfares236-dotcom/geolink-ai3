from datetime import datetime, timezone

import pytest

from ai_task_protocol import TaskRequest
from external_handoff_store import ExternalHandoffStore
from external_task_protocol import ExternalTaskEnvelope
from budget_ledger import BudgetLedger
from model_task_adapter import create_model_task_handler
from model_gateway import ModelGateway
from task_queue import SQLiteTaskQueue
from usage_ledger import UsageLedger
from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry
from worker_service import WorkerService


def make_service(tmp_path, handler, *, idle_poll_seconds=0.01):
    queue = SQLiteTaskQueue(str(tmp_path / "service.sqlite3"))
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition("service-worker", "Service worker", "general", ("service.task",)),
        handler,
    )
    return queue, WorkerService(
        WorkerDispatcher(queue, registry),
        "service-runtime",
        idle_poll_seconds=idle_poll_seconds,
        initial_error_backoff_seconds=0.01,
        max_error_backoff_seconds=0.05,
    )


def test_service_publishes_start_and_stop_presence_without_task_payloads(tmp_path):
    class Presence:
        def __init__(self):
            self.snapshots = []

        def record_snapshot(self, workers, *, runtime_worker_id, runtime_status, stats):
            self.snapshots.append({
                "workers": workers,
                "runtime_worker_id": runtime_worker_id,
                "runtime_status": runtime_status,
                "stats": dict(stats),
            })

    presence = Presence()
    queue = SQLiteTaskQueue(str(tmp_path / "presence-service.sqlite3"))
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition("research_worker", "Researcher", "researcher",
                         ("service.task",), ("evidence-research",), "mock"),
        lambda payload, context: {"ok": True},
    )
    service = WorkerService(
        WorkerDispatcher(queue, registry), "runtime-presence",
        presence_store=presence,
    )
    queue.enqueue("service.task", {"secret_payload": "must-not-be-recorded"})
    stats = service.run_forever(max_tasks=1)
    assert stats["jobs_completed"] == 1
    assert [row["runtime_status"] for row in presence.snapshots] == ["running", "stopped"]
    assert presence.snapshots[-1]["runtime_worker_id"] == "runtime-presence"
    assert presence.snapshots[-1]["workers"][0]["worker_id"] == "research_worker"
    assert "secret_payload" not in str(presence.snapshots)


def test_presence_heartbeat_continues_during_long_running_handler(tmp_path):
    import time

    class Presence:
        def __init__(self):
            self.statuses = []

        def record_snapshot(self, workers, *, runtime_worker_id, runtime_status, stats):
            self.statuses.append(runtime_status)

    presence = Presence()
    queue = SQLiteTaskQueue(str(tmp_path / "busy-presence-service.sqlite3"))
    registry = WorkerRegistry()
    def slow_handler(payload, context):
        time.sleep(1.15)
        return {"ok": True}
    registry.register(
        WorkerDefinition("busy_worker", "Busy worker", "general", ("service.busy",)),
        slow_handler,
    )
    service = WorkerService(
        WorkerDispatcher(queue, registry), "runtime-busy-presence",
        presence_store=presence, presence_heartbeat_seconds=1.0,
    )
    queue.enqueue("service.busy", {"task": "long"})
    stats = service.run_forever(max_tasks=1)
    assert stats["jobs_completed"] == 1
    assert presence.statuses.count("running") >= 2
    assert presence.statuses[-1] == "stopped"


def test_presence_store_failure_does_not_interrupt_worker_execution(tmp_path):
    class BrokenPresence:
        def record_snapshot(self, *args, **kwargs):
            raise RuntimeError("telemetry database unavailable")

    queue, service = make_service(
        tmp_path, lambda payload, context: {"ok": True},
    )
    service.presence_store = BrokenPresence()
    queue.enqueue("service.task", {"value": "continue"})
    stats = service.run_forever(max_tasks=1)
    assert stats["jobs_completed"] == 1
    assert stats["presence_errors"] == 2


def test_service_processes_multiple_jobs_then_stops_at_limit(tmp_path):
    calls = []
    queue, service = make_service(
        tmp_path, lambda payload, context: calls.append(payload["value"]) or {"ok": True}
    )
    queue.enqueue("service.task", {"value": 1})
    queue.enqueue("service.task", {"value": 2})

    stats = service.run_forever(max_tasks=2)

    assert stats["status"] == "stopped"
    assert stats["jobs_completed"] == 2
    assert stats["processed_tasks"] == 2
    assert calls == [1, 2]


def test_service_waits_when_idle_and_can_be_stopped_by_handler(tmp_path):
    service_ref = {}

    def stop_after_job(payload, context):
        service_ref["service"].request_stop()
        return {"stopped": True}

    queue, service = make_service(tmp_path, stop_after_job)
    service_ref["service"] = service
    queue.enqueue("service.task", {"value": "stop"})

    stats = service.run_forever()

    assert stats["status"] == "stopped"
    assert stats["jobs_completed"] == 1
    assert stats["processed_tasks"] == 1


def test_service_reports_dispatch_errors_without_exposing_error_text(tmp_path):
    class BrokenDispatcher(WorkerDispatcher):
        def __init__(self):
            pass

        def dispatch_once(self, worker_id):
            raise RuntimeError("token=do-not-log-this")

    service = WorkerService(
        BrokenDispatcher(),
        "service-runtime",
        idle_poll_seconds=0.01,
        initial_error_backoff_seconds=0.01,
        max_error_backoff_seconds=0.02,
    )
    original = service.run_once
    calls = {"count": 0}

    def stop_after_error():
        calls["count"] += 1
        if calls["count"] == 1:
            service.request_stop()
        return original()

    service.run_once = stop_after_error
    stats = service.run_forever()
    assert stats["dispatch_errors"] == 1
    assert stats["last_error_type"] == "RuntimeError"
    assert "do-not-log-this" not in str(stats)


def test_default_model_worker_runs_ai_task_in_mock_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "jobs.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_ID", "test-model-worker")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")
    monkeypatch.delenv("GEOLINK_ALLOW_PAID_CALLS", raising=False)

    from worker_service import build_default_service

    service = build_default_service()
    request = TaskRequest(
        task_id="background-task-1",
        task_type="ai.task",
        objective="Prepare a concise project status report",
        preferred_provider="mock",
    )
    service.dispatcher.queue.enqueue(
        "ai.task",
        {"task_request": request.to_dict()},
        idempotency_key="background-task-1",
    )

    stats = service.run_forever(max_tasks=1)
    job = service.dispatcher.queue.list_jobs()[0]

    assert stats["jobs_completed"] == 1
    assert job["result"]["status"] == "completed"
    assert job["result"]["is_mock"] is True
    assert job["result"]["summary"].startswith("[MOCK:mock]")


def test_default_worker_routes_explicit_ollama_tasks_to_local_gateway(tmp_path, monkeypatch):
    class FakeOllamaGateway:
        def __init__(self):
            self.calls = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "ok": True,
                "text": "Local model completed the task.",
                "provider": "ollama",
                "model": "test-local-model",
                "is_mock": False,
            }

    import worker_service
    fake_gateway = FakeOllamaGateway()
    monkeypatch.setattr(worker_service, "OllamaGateway", lambda: fake_gateway)
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "ollama-jobs.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "ollama-usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_ID", "ollama-test-worker")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "ollama")
    monkeypatch.delenv("GEOLINK_ALLOW_PAID_CALLS", raising=False)

    from worker_service import build_default_service
    service = build_default_service()
    request = TaskRequest(
        task_id="ollama-background-task",
        task_type="ai.task",
        objective="Summarize the local project",
        preferred_provider="ollama",
    )
    service.dispatcher.queue.enqueue(
        "ai.task",
        {"task_request": request.to_dict()},
        idempotency_key=request.task_id,
    )

    stats = service.run_forever(max_tasks=1)
    job = service.dispatcher.queue.list_jobs()[0]

    assert stats["jobs_completed"] == 1
    assert job["result"]["provider"] == "ollama"
    assert job["result"]["is_mock"] is False
    assert fake_gateway.calls[0]["provider"] == "ollama"
    assert fake_gateway.calls[0]["prompt"] == request.objective


def test_default_worker_rejects_unknown_provider_without_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "bad-provider.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "unknown-provider")
    from worker_service import build_default_service

    with pytest.raises(ValueError, match="not a supported provider"):
        build_default_service()


def test_default_worker_denies_paid_provider_without_trusted_approval(tmp_path, monkeypatch):
    class FakeGateway:
        def __init__(self):
            self.calls = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return {"ok": True, "text": "should not execute", "provider": "gemini", "is_mock": False}

    import worker_service
    fake = FakeGateway()
    monkeypatch.setattr(worker_service, "ModelGateway", lambda: fake)
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "denied-jobs.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "denied-usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_ID", "denied-paid-worker")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "configured-test-value")
    monkeypatch.setenv("GEOLINK_ALLOW_PAID_CALLS", "true")
    monkeypatch.delenv("GEOLINK_PROVIDER_APPROVAL_ID", raising=False)
    monkeypatch.delenv("GEOLINK_PROVIDER_APPROVED_BY", raising=False)
    monkeypatch.delenv("GEOLINK_PROVIDER_APPROVAL_TASK_ID", raising=False)
    monkeypatch.delenv("GEOLINK_APPROVED_PROVIDERS", raising=False)

    from worker_service import build_default_service
    service = build_default_service()
    request = TaskRequest(
        task_id="paid-denied-task", task_type="ai.task",
        objective="Must be denied", preferred_provider="gemini",
    )
    service.dispatcher.queue.enqueue("ai.task", {"task_request": request.to_dict()})
    stats = service.run_forever(max_tasks=1)
    job = service.dispatcher.queue.list_jobs()[0]

    assert stats["jobs_failed"] == 1
    assert job["status"] == "failed"
    assert fake.calls == []


def test_default_worker_uses_only_explicit_deployment_provider_allowlist(tmp_path, monkeypatch):
    class FakeGateway:
        def __init__(self):
            self.calls = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "ok": True, "text": "Approved test execution",
                "provider": "gemini", "is_mock": False,
            }

    import worker_service
    fake = FakeGateway()
    monkeypatch.setattr(worker_service, "ModelGateway", lambda: fake)
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "approved-jobs.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "approved-usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_ID", "approved-paid-worker")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "configured-test-value")
    monkeypatch.setenv("GEOLINK_ALLOW_PAID_CALLS", "true")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_ID", "approval-test-1")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVED_BY", "operator-test-1")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_TASK_ID", "paid-approved-task")
    monkeypatch.setenv("GEOLINK_APPROVED_MODELS", "gemini-2.5-flash")
    monkeypatch.setenv("GEOLINK_APPROVED_PROVIDERS", "gemini")

    from worker_service import build_default_service
    ledger = BudgetLedger(str(tmp_path / "approved-budget.sqlite3"))
    ledger.configure_budget(
        scope_type="project", scope_id="approved-project",
        limit_minor=500, currency="USD", policy_ref="approved-policy",
    )
    ledger.configure_budget(
        scope_type="run", scope_id="paid-approved-task",
        limit_minor=300, currency="USD", policy_ref="approved-policy",
    )
    service = build_default_service(
        budget_ledger=ledger,
        quote_resolver=lambda request, provider: {
            "amount_minor": 100, "currency": "USD", "quote_ref": "approved-quote",
        },
        settlement_resolver=lambda request, provider, result: {
            "actual_minor": 80, "settlement_ref": "approved-settlement",
        },
    )
    request = TaskRequest(
        task_id="paid-approved-task", task_type="ai.task",
        objective="Use the approved test adapter", preferred_provider="gemini",
        project_id="approved-project",
    )
    service.dispatcher.queue.enqueue("ai.task", {"task_request": request.to_dict()})
    stats = service.run_forever(max_tasks=1)
    job = service.dispatcher.queue.list_jobs()[0]

    assert stats["jobs_completed"] == 1
    assert job["result"]["provider"] == "gemini"
    assert fake.calls[0]["provider"] == "gemini"


def test_mock_default_worker_routes_ollama_task_to_local_adapter(tmp_path, monkeypatch):
    class FakeOllamaGateway:
        def __init__(self):
            self.calls = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "ok": True, "text": "Local-only Ollama response",
                "provider": "ollama", "is_mock": False,
            }

    import worker_service
    local_gateway = FakeOllamaGateway()
    monkeypatch.setattr(worker_service, "OllamaGateway", lambda: local_gateway)
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "mock-ollama-jobs.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "mock-ollama-usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_ID", "mock-default-ollama-task-worker")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")
    monkeypatch.delenv("GEOLINK_ALLOW_PAID_CALLS", raising=False)

    from worker_service import build_default_service
    service = build_default_service()
    request = TaskRequest(
        task_id="ollama-from-mock-worker", task_type="ai.task",
        objective="Use local model only", preferred_provider="ollama",
    )
    service.dispatcher.queue.enqueue("ai.task", {"task_request": request.to_dict()})
    stats = service.run_forever(max_tasks=1)
    job = service.dispatcher.queue.list_jobs()[0]

    assert stats["jobs_completed"] == 1
    assert job["result"]["provider"] == "ollama"
    assert local_gateway.calls[0]["provider"] == "ollama"


def test_default_worker_can_opt_into_budgeted_paid_execution(tmp_path, monkeypatch):
    class FakeGateway:
        def __init__(self):
            self.calls = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "ok": True, "text": "Budgeted integration result",
                "provider": "gemini", "is_mock": False,
                "input_tokens": 12, "output_tokens": 8,
            }

    import worker_service
    fake = FakeGateway()
    monkeypatch.setattr(worker_service, "ModelGateway", lambda: fake)
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "budgeted-jobs.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "budgeted-usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_ID", "budgeted-worker")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "configured-test-value")
    monkeypatch.setenv("GEOLINK_ALLOW_PAID_CALLS", "true")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_ID", "approval-budget-worker")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVED_BY", "operator-budget-worker")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_TASK_ID", "budgeted-worker-task")
    monkeypatch.setenv("GEOLINK_APPROVED_MODELS", "gemini-2.5-flash")
    monkeypatch.setenv("GEOLINK_APPROVED_PROVIDERS", "gemini")

    ledger = BudgetLedger(str(tmp_path / "worker-budget.sqlite3"))
    ledger.configure_budget(
        scope_type="project", scope_id="project-worker-budget",
        limit_minor=1000, currency="USD", policy_ref="policy-worker",
    )
    ledger.configure_budget(
        scope_type="run", scope_id="budgeted-worker-task",
        limit_minor=500, currency="USD", policy_ref="policy-worker",
    )

    from worker_service import build_default_service
    service = build_default_service(
        budget_ledger=ledger,
        quote_resolver=lambda request, provider: {
            "amount_minor": 120, "currency": "USD", "quote_ref": "worker-quote-1",
        },
        settlement_resolver=lambda request, provider, result: {
            "actual_minor": 95, "settlement_ref": "worker-settlement-1",
        },
    )
    request = TaskRequest(
        task_id="budgeted-worker-task", task_type="ai.task",
        objective="Run through the budget gate", preferred_provider="gemini",
        project_id="project-worker-budget",
    )
    service.dispatcher.queue.enqueue(
        "ai.task", {"task_request": request.to_dict()},
        idempotency_key=request.task_id,
    )

    stats = service.run_forever(max_tasks=1)
    job = service.dispatcher.queue.list_jobs()[0]
    project = ledger.summary(scope_type="project", scope_id="project-worker-budget")
    run = ledger.summary(scope_type="run", scope_id="budgeted-worker-task")

    assert stats["jobs_completed"] == 1
    assert job["result"]["status"] == "completed"
    assert job["result"]["provider"] == "gemini"
    assert len(fake.calls) == 1
    assert project["reserved_minor"] == 0 and project["spent_minor"] == 95
    assert run["reserved_minor"] == 0 and run["spent_minor"] == 95


def test_default_worker_requires_all_budget_dependencies_together(tmp_path, monkeypatch):
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "partial-budget-jobs.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "partial-budget-usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")
    from worker_service import build_default_service

    with pytest.raises(ValueError, match="must be supplied together"):
        build_default_service(quote_resolver=lambda request, provider: {})

    # Invalid deployment configuration must fail before opening runtime databases.
    assert not (tmp_path / "partial-budget-jobs.sqlite3").exists()
    assert not (tmp_path / "partial-budget-usage.sqlite3").exists()


def _external_envelope(task_type="research.task"):
    request = TaskRequest(
        task_id="external-service-task",
        task_type=task_type,
        objective="Run through the registered service worker",
        idempotency_key="external-service-request",
        project_id="project-service",
    )
    return ExternalTaskEnvelope(
        correlation_id="external-service-correlation",
        idempotency_key="external-service-handoff",
        actor_id="external-service-actor",
        created_at=datetime.now(timezone.utc).isoformat(),
        request=request,
    )


def test_service_external_handoff_uses_same_registered_queue_and_executes(tmp_path):
    calls = []
    queue, service = make_service(
        tmp_path, lambda payload, context: calls.append(payload["task_request"]["task_id"])
        or {"processed": True},
    )
    store = ExternalHandoffStore(str(tmp_path / "external-handoffs.sqlite3"))
    bridge = service.create_external_handoff_bridge(
        store,
        authenticate=lambda actor: actor == "external-service-actor",
        authorize=lambda actor, task: actor == "external-service-actor"
        and task.project_id == "project-service",
        task_type_routes={"research.task": "service.task"},
    )

    assert bridge.task_queue is service.dispatcher.queue is queue
    envelope = _external_envelope()
    submitted = bridge.submit(
        envelope, authenticated_actor_id="external-service-actor"
    )
    assert submitted["enqueued"] is True
    assert submitted["job"]["task_type"] == "service.task"

    stats = service.run_forever(max_tasks=1)
    refreshed = bridge.refresh_status(
        envelope, authenticated_actor_id="external-service-actor"
    )

    assert stats["jobs_completed"] == 1
    assert calls == ["external-service-task"]
    assert refreshed["handoff"]["state"] == "completed"
    assert refreshed["job"]["status"] == "completed"


def test_service_external_handoff_rejects_unregistered_routes(tmp_path):
    queue, service = make_service(tmp_path, lambda payload, context: {"ok": True})
    store = ExternalHandoffStore(str(tmp_path / "unregistered-handoffs.sqlite3"))
    bridge = service.create_external_handoff_bridge(
        store,
        authenticate=lambda actor: True,
        authorize=lambda actor, task: True,
    )

    with pytest.raises(ValueError, match="registered worker"):
        bridge.submit(
            _external_envelope(), authenticated_actor_id="external-service-actor"
        )

    assert queue.list_jobs() == []
    assert store.get("external-service-correlation")["state"] == "authorized"


def test_default_service_registers_additional_specialist_workers(tmp_path, monkeypatch):
    from worker_runtime import WorkerDefinition
    from worker_service import build_default_service

    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "sqlite")
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "specialists.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "specialists-usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")
    monkeypatch.delenv("GEOLINK_ALLOW_PAID_CALLS", raising=False)

    service = build_default_service(additional_workers=[(
        WorkerDefinition(
            "research-specialist", "Research specialist", "researcher",
            ("research.specialist",), ("web-research",), "gemini",
        ),
        lambda payload, context: {"specialist": True},
    )])
    registered = service.dispatcher.registry.for_task_type("research.specialist")
    assert registered is not None
    assert registered.definition.worker_id == "research-specialist"


def test_invalid_budget_backend_fails_before_runtime_database_creation(tmp_path, monkeypatch):
    from worker_service import build_default_service

    jobs_path = tmp_path / "invalid-ledger-jobs.sqlite3"
    usage_path = tmp_path / "invalid-ledger-usage.sqlite3"
    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "sqlite")
    monkeypatch.setenv("GEOLINK_DB_PATH", str(jobs_path))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(usage_path))
    monkeypatch.delenv("GEOLINK_ALLOW_PAID_CALLS", raising=False)
    monkeypatch.delenv("GEOLINK_PROVIDER_APPROVED_BY", raising=False)
    monkeypatch.delenv("GEOLINK_PROVIDER_APPROVAL_ID", raising=False)
    monkeypatch.delenv("GEOLINK_PROVIDER_APPROVAL_TASK_ID", raising=False)
    monkeypatch.delenv("GEOLINK_APPROVED_PROVIDERS", raising=False)
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")

    with pytest.raises(TypeError, match="BudgetLedgerBackend"):
        build_default_service(
            budget_ledger=object(),
            quote_resolver=lambda request, provider: {},
            settlement_resolver=lambda request, provider, result: {},
            trusted_approval_resolver=lambda request: None,
        )
    assert not jobs_path.exists()
    assert not usage_path.exists()


def test_worker_service_closes_injected_budget_backend(tmp_path, monkeypatch):
    from worker_service import build_default_service

    class ClosableLedger:
        def __init__(self):
            self.closed = 0
        def configure_budget(self, **kwargs): pass
        def reserve(self, **kwargs): pass
        def settle(self, *args, **kwargs): pass
        def release(self, *args, **kwargs): pass
        def summary(self, **kwargs): pass
        def close(self): self.closed += 1

    ledger = ClosableLedger()
    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "sqlite")
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "close-jobs.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "close-usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")
    monkeypatch.delenv("GEOLINK_ALLOW_PAID_CALLS", raising=False)

    service = build_default_service(
        budget_ledger=ledger,
        quote_resolver=lambda request, provider: {},
        settlement_resolver=lambda request, provider, result: {},
        trusted_approval_resolver=lambda request: None,
    )
    service.close()
    assert ledger.closed == 1


def test_specialist_model_handler_defaults_to_its_registered_provider():
    from types import SimpleNamespace
    from ai_task_protocol import TaskRequest
    from worker_runtime import WorkerDefinition
    from worker_service import create_model_worker_handler

    class FakeGateway:
        def __init__(self):
            self.calls = []
        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return {"ok": True, "text": "local specialist result",
                    "provider": "ollama", "model": "local-test", "is_mock": False}

    definition = WorkerDefinition(
        "local-specialist", "Local specialist", "general",
        ("ai.task",), ("local-model",), "ollama",
    )
    gateway = FakeGateway()
    handler = create_model_worker_handler(definition, gateway=gateway)
    request = TaskRequest(
        task_id="local-specialist-task", task_type="ai.task",
        objective="Run a local specialist task",
    )
    result = handler(
        {"task_request": request.to_dict()},
        SimpleNamespace(definition=definition),
    )
    assert result["status"] == "completed"
    assert gateway.calls[0]["provider"] == "ollama"


def test_paid_specialist_model_requires_trusted_approval_and_budget():
    import pytest
    from worker_runtime import WorkerDefinition
    from worker_service import create_model_worker_handler

    definition = WorkerDefinition(
        "paid-specialist", "Paid specialist", "general",
        ("ai.task",), ("analysis",), "gemini",
    )
    with pytest.raises(ValueError, match="budget enforcement"):
        create_model_worker_handler(definition)


def test_trusted_paid_approval_without_budget_dependencies_is_rejected(tmp_path, monkeypatch):
    from worker_service import build_default_service

    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "no-budget-jobs.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "no-budget-usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "gemini")
    monkeypatch.setenv("GEOLINK_ALLOW_PAID_CALLS", "true")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_ID", "approval-no-budget")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVED_BY", "operator-no-budget")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_TASK_ID", "task-no-budget")
    monkeypatch.setenv("GEOLINK_APPROVED_MODELS", "gemini-2.5-flash")
    monkeypatch.setenv("GEOLINK_APPROVED_PROVIDERS", "gemini")

    with pytest.raises(ValueError, match="requires budget_ledger"):
        build_default_service()
    assert not (tmp_path / "no-budget-jobs.sqlite3").exists()
    assert not (tmp_path / "no-budget-usage.sqlite3").exists()



def test_default_worker_routes_to_approved_openrouter_free_model_without_budget(tmp_path, monkeypatch):
    import worker_service

    class FakeGateway:
        def __init__(self):
            self.calls = []
        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "ok": True, "text": "free-only test result",
                "provider": "openrouter", "model": kwargs["model_name"],
                "is_mock": False,
            }

    fake = FakeGateway()
    monkeypatch.setattr(worker_service, "ModelGateway", lambda: fake)
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "openrouter-free-jobs.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "openrouter-free-usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "configured-test-value")
    monkeypatch.setenv("GEOLINK_ALLOW_FREE_CALLS", "true")
    monkeypatch.setenv("GEOLINK_ALLOW_PAID_CALLS", "false")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_ID", "approval-openrouter-free")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVED_BY", "operator-openrouter-free")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_TASK_ID", "openrouter-free-task")
    monkeypatch.setenv("GEOLINK_APPROVED_PROVIDERS", "openrouter")
    monkeypatch.setenv("GEOLINK_APPROVED_MODELS", "openai/gpt-oss-20b:free")

    service = worker_service.build_default_service()
    request = TaskRequest(
        task_id="openrouter-free-task", task_type="ai.task",
        objective="Use an approved free-only model",
        preferred_provider="openrouter", model_name="openai/gpt-oss-20b:free",
    )
    service.dispatcher.queue.enqueue("ai.task", {"task_request": request.to_dict()})
    stats = service.run_forever(max_tasks=1)
    job = service.dispatcher.queue.list_jobs()[0]

    assert stats["jobs_completed"] == 1
    assert job["result"]["provider"] == "openrouter"
    assert fake.calls[0]["model_name"] == "openai/gpt-oss-20b:free"
    assert not (tmp_path / "openrouter-free-budget.sqlite3").exists()
    service.close()


def test_default_worker_rejects_free_only_route_without_free_approval(tmp_path, monkeypatch):
    import worker_service

    class FakeGateway:
        def __init__(self):
            self.calls = []
        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return {"ok": True, "text": "must not execute", "provider": "openrouter",
                    "model": kwargs.get("model_name"), "is_mock": False}

    fake = FakeGateway()
    monkeypatch.setattr(worker_service, "ModelGateway", lambda: fake)
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "openrouter-denied-jobs.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "openrouter-denied-usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "configured-test-value")
    monkeypatch.delenv("GEOLINK_ALLOW_FREE_CALLS", raising=False)
    monkeypatch.delenv("GEOLINK_ALLOW_PAID_CALLS", raising=False)
    monkeypatch.delenv("GEOLINK_PROVIDER_APPROVAL_ID", raising=False)
    monkeypatch.delenv("GEOLINK_PROVIDER_APPROVED_BY", raising=False)
    monkeypatch.delenv("GEOLINK_PROVIDER_APPROVAL_TASK_ID", raising=False)
    monkeypatch.delenv("GEOLINK_APPROVED_PROVIDERS", raising=False)
    monkeypatch.delenv("GEOLINK_APPROVED_MODELS", raising=False)

    service = worker_service.build_default_service()
    request = TaskRequest(
        task_id="openrouter-denied-task", task_type="ai.task",
        objective="Must be rejected without explicit free approval",
        preferred_provider="openrouter", model_name="openai/gpt-oss-20b:free",
    )
    service.dispatcher.queue.enqueue("ai.task", {"task_request": request.to_dict()})
    stats = service.run_forever(max_tasks=1)
    assert stats["jobs_failed"] == 1
    assert fake.calls == []
    service.close()



def test_free_only_worker_can_resolve_approval_per_task_without_budget():
    from types import SimpleNamespace
    from provider_approval import TrustedProviderApproval
    from provider_registry import ProviderRegistry
    from worker_runtime import WorkerDefinition
    from worker_service import create_model_worker_handler

    class FakeGateway:
        def __init__(self):
            self.calls = []
        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "ok": True, "text": "resolver-authorized free result",
                "provider": "openrouter", "model": kwargs["model_name"],
                "is_mock": False,
            }

    definition = WorkerDefinition(
        "openrouter-specialist", "OpenRouter specialist", "researcher",
        ("ai.task",), ("free-model-routing",), "openrouter",
    )
    gateway = FakeGateway()
    registry = ProviderRegistry(environ={"OPENROUTER_API_KEY": "configured"})
    handler = create_model_worker_handler(
        definition, gateway=gateway, provider_registry=registry,
        trusted_approval_resolver=lambda request: TrustedProviderApproval(
            "approval-" + request.task_id, request.task_id, "policy-service",
            frozenset({"openrouter"}), False,
            allowed_models=frozenset({"openai/gpt-oss-20b:free"}),
            allow_free_calls=True,
        ),
    )
    request = TaskRequest(
        task_id="resolver-free-task", task_type="ai.task",
        objective="Execute only the approved free model",
        preferred_provider="openrouter", model_name="openai/gpt-oss-20b:free",
    )
    result = handler(
        {"task_request": request.to_dict()},
        SimpleNamespace(definition=definition),
    )
    assert result["status"] == "completed"
    assert gateway.calls[0]["model_name"] == "openai/gpt-oss-20b:free"


def test_service_stops_after_a_bounded_runtime(tmp_path):
    queue, service = make_service(tmp_path, lambda payload, context: {"ok": True})
    stats = service.run_forever(max_runtime_seconds=1)
    assert stats["status"] == "stopped"
    assert stats["stop_reason"] == "max_runtime"
    assert stats["processed_tasks"] == 0
    assert stats["duration_seconds"] >= 1


def test_service_rejects_invalid_runtime_limit(tmp_path):
    queue, service = make_service(tmp_path, lambda payload, context: {"ok": True})
    with pytest.raises(ValueError, match="between 1 and 21600"):
        service.run_forever(max_runtime_seconds=0.5)



def test_mock_worker_refuses_shared_postgres_queue_without_explicit_test_opt_in(monkeypatch):
    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "postgresql")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")
    monkeypatch.delenv("GEOLINK_ALLOW_MOCK_CLOUD_TASKS", raising=False)

    from worker_service import build_default_service

    with pytest.raises(ValueError, match="mock workers cannot claim a shared PostgreSQL queue"):
        build_default_service()


def test_mock_worker_requires_explicit_opt_in_for_postgres_even_when_flag_is_false(monkeypatch):
    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "postgresql")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")
    monkeypatch.setenv("GEOLINK_ALLOW_MOCK_CLOUD_TASKS", "false")

    from worker_service import build_default_service

    with pytest.raises(ValueError, match="GEOLINK_ALLOW_MOCK_CLOUD_TASKS=true"):
        build_default_service()


@pytest.mark.parametrize("opt_in", ["true", "TRUE", "1", "yes"])
def test_mock_worker_can_be_explicitly_enabled_for_dedicated_postgres_test_queue(
    tmp_path, monkeypatch, opt_in
):
    from task_queue import SQLiteTaskQueue
    import worker_service

    queue = SQLiteTaskQueue(str(tmp_path / "dedicated-mock-test-queue.sqlite3"))
    monkeypatch.setattr(
        worker_service, "create_queue_from_environment", lambda **kwargs: queue
    )
    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "postgresql")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")
    monkeypatch.setenv("GEOLINK_ALLOW_MOCK_CLOUD_TASKS", opt_in)
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "mock-usage.sqlite3"))

    service = worker_service.build_default_service()
    assert service.dispatcher.queue is queue
    service.close()


def test_mock_postgres_guard_fails_before_opening_any_queue_connection(monkeypatch):
    import worker_service

    def unexpected_queue_creation(**kwargs):
        pytest.fail("queue connection must not be opened for a denied mock PostgreSQL worker")

    monkeypatch.setattr(worker_service, "create_queue_from_environment", unexpected_queue_creation)
    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "postgresql")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")
    monkeypatch.delenv("GEOLINK_ALLOW_MOCK_CLOUD_TASKS", raising=False)

    with pytest.raises(ValueError, match="mock workers cannot claim a shared PostgreSQL queue"):
        worker_service.build_default_service()


def test_postgres_provider_approval_backend_requires_openrouter_credential(monkeypatch):
    import worker_service

    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "postgresql")
    monkeypatch.setenv("GEOLINK_DATABASE_URL", "postgresql+psycopg://user:pass@localhost/geolink")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "openrouter")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "postgresql")
    monkeypatch.setenv("GEOLINK_ALLOW_FREE_CALLS", "false")
    monkeypatch.setenv("GEOLINK_ALLOW_PAID_CALLS", "false")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    with pytest.raises(ValueError, match="OPENROUTER_API_KEY is required"):
        worker_service.build_default_service()


def test_default_worker_service_registers_specialists_with_isolated_task_routes(tmp_path, monkeypatch):
    from worker_service import build_default_service

    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "specialists.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "specialists-usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "sqlite")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")
    monkeypatch.delenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", raising=False)
    monkeypatch.delenv("GEOLINK_ALLOW_PAID_CALLS", raising=False)
    monkeypatch.delenv("GEOLINK_ALLOW_FREE_CALLS", raising=False)
    service = build_default_service()
    try:
        registry = service.dispatcher.registry
        assert registry.for_task_type("ai.task.research").definition.worker_id == "research_worker"
        assert registry.for_task_type("ai.task.coding").definition.worker_id == "coding_worker"
        assert registry.for_task_type("ai.task.security").definition.worker_id == "security_worker"
        assert registry.for_task_type("ai.task.operations").definition.worker_id == "operations_worker"
        assert registry.for_task_type("ai.task").definition.worker_id == "geolink-model-worker"
    finally:
        service.close()
