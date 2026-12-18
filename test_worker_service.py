import threading
import time

import pytest

from ai_task_protocol import TaskRequest
from model_task_adapter import create_model_task_handler
from model_gateway import ModelGateway
from task_queue import SQLiteTaskQueue
from usage_ledger import UsageLedger
from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry
from worker_service import WorkerFleet, WorkerService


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


def test_worker_fleet_executes_jobs_concurrently_with_bounded_workers(tmp_path):
    lock = threading.Lock()
    active = {"count": 0, "peak": 0}

    def handler(payload, context):
        with lock:
            active["count"] += 1
            active["peak"] = max(active["peak"], active["count"])
        time.sleep(0.2)
        with lock:
            active["count"] -= 1
        return {"value": payload["value"]}

    queue, service = make_service(tmp_path, handler)
    queue.enqueue("service.task", {"value": 1})
    queue.enqueue("service.task", {"value": 2})

    fleet = WorkerFleet(service, concurrency=2)
    stats = fleet.run_forever(max_tasks_per_worker=1)

    assert stats["status"] == "stopped"
    assert stats["concurrency"] == 2
    assert stats["jobs_completed"] == 2
    assert stats["processed_tasks"] == 2
    assert active["peak"] == 2
    assert len({worker["worker_id"] for worker in stats["workers"]}) == 2


def test_worker_fleet_rejects_unbounded_or_invalid_concurrency(tmp_path):
    _, service = make_service(tmp_path, lambda payload, context: {"ok": True})
    for invalid in (0, -1, 33, True, 1.5, "2"):
        with pytest.raises(ValueError, match="concurrency"):
            WorkerFleet(service, concurrency=invalid)
