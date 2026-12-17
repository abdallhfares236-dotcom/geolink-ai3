"""Continuously poll GeoLink's durable queue from a dedicated worker process.

Run with `python -m worker_service`. The default worker uses the mock model
provider and performs no paid provider calls. Ollama can be selected explicitly
for a worker running on the same host as its loopback Ollama service.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
import signal
import threading
import time
from typing import Any

from model_gateway import ModelGateway
from model_task_adapter import create_model_task_handler
from ollama_gateway import OllamaGateway
from task_queue import SQLiteTaskQueue
from usage_ledger import UsageLedger
from worker_runtime import (
    WorkerDefinition,
    WorkerDispatcher,
    WorkerRegistry,
)


class WorkerService:
    """Long-lived polling loop around a registry-backed WorkerDispatcher."""

    def __init__(
        self,
        dispatcher: WorkerDispatcher,
        worker_id: str,
        *,
        idle_poll_seconds: float = 2.0,
        initial_error_backoff_seconds: float = 1.0,
        max_error_backoff_seconds: float = 30.0,
    ) -> None:
        if not isinstance(dispatcher, WorkerDispatcher):
            raise TypeError("dispatcher must be a WorkerDispatcher")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 120:
            raise ValueError("worker_id must be a non-empty string of at most 120 characters")
        for name, value in (
            ("idle_poll_seconds", idle_poll_seconds),
            ("initial_error_backoff_seconds", initial_error_backoff_seconds),
            ("max_error_backoff_seconds", max_error_backoff_seconds),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ValueError(f"{name} must be a positive number")
        if initial_error_backoff_seconds > max_error_backoff_seconds:
            raise ValueError("initial error backoff cannot exceed maximum backoff")
        self.dispatcher = dispatcher
        self.worker_id = worker_id.strip()
        self.idle_poll_seconds = min(float(idle_poll_seconds), 60.0)
        self.initial_error_backoff_seconds = min(float(initial_error_backoff_seconds), 60.0)
        self.max_error_backoff_seconds = min(float(max_error_backoff_seconds), 300.0)
        self._stop_event = threading.Event()

    def request_stop(self) -> None:
        """Ask the service to stop after its current dispatch attempt."""
        self._stop_event.set()

    def run_once(self) -> dict[str, Any]:
        """Process at most one supported job, or return idle."""
        return self.dispatcher.dispatch_once(self.worker_id)

    def run_forever(self, *, max_tasks: int | None = None) -> dict[str, Any]:
        """Poll until stopped; max_tasks is intended for smoke tests and one-shot jobs."""
        if max_tasks is not None and (
            not isinstance(max_tasks, int) or isinstance(max_tasks, bool) or max_tasks < 1
        ):
            raise ValueError("max_tasks must be a positive integer or None")

        started = time.time()
        processed = 0
        stats: dict[str, Any] = {
            "worker_id": self.worker_id,
            "status": "running",
            "jobs_completed": 0,
            "jobs_failed": 0,
            "jobs_lease_lost": 0,
            "idle_polls": 0,
            "dispatch_errors": 0,
            "last_error_type": None,
            "started_at": started,
        }
        backoff = self.initial_error_backoff_seconds

        while not self._stop_event.is_set():
            try:
                result = self.run_once()
                backoff = self.initial_error_backoff_seconds
            except Exception as exc:
                stats["dispatch_errors"] += 1
                stats["last_error_type"] = type(exc).__name__
                self._stop_event.wait(backoff)
                backoff = min(backoff * 2.0, self.max_error_backoff_seconds)
                continue

            status = result.get("status") if isinstance(result, dict) else None
            if status == "idle":
                stats["idle_polls"] += 1
                self._stop_event.wait(self.idle_poll_seconds)
                continue

            processed += 1
            if status == "completed":
                stats["jobs_completed"] += 1
            elif status == "failed":
                stats["jobs_failed"] += 1
            elif status == "lease_lost":
                stats["jobs_lease_lost"] += 1
            else:
                stats["jobs_failed"] += 1
                stats["last_error_type"] = "UnexpectedDispatchStatus"

            if max_tasks is not None and processed >= max_tasks:
                break

        stats["status"] = "stopped"
        stats["processed_tasks"] = processed
        stats["stopped_at"] = time.time()
        stats["duration_seconds"] = round(stats["stopped_at"] - started, 3)
        return stats



class WorkerFleet:
    """Run a bounded set of worker loops over one trusted dispatcher and queue."""

    def __init__(self, service: WorkerService, *, concurrency: int = 1) -> None:
        if not isinstance(service, WorkerService):
            raise TypeError("service must be a WorkerService")
        if (
            not isinstance(concurrency, int)
            or isinstance(concurrency, bool)
            or not 1 <= concurrency <= 32
        ):
            raise ValueError("concurrency must be an integer between 1 and 32")
        self.concurrency = concurrency
        if concurrency == 1:
            self.services = [service]
        else:
            if len(service.worker_id) > 116:
                raise ValueError("base worker_id is too long for fleet identities")
            self.services = [
                WorkerService(
                    service.dispatcher,
                    f"{service.worker_id}-{index:02d}",
                    idle_poll_seconds=service.idle_poll_seconds,
                    initial_error_backoff_seconds=service.initial_error_backoff_seconds,
                    max_error_backoff_seconds=service.max_error_backoff_seconds,
                )
                for index in range(1, concurrency + 1)
            ]

    def request_stop(self) -> None:
        """Request a graceful stop from every worker loop."""
        for service in self.services:
            service.request_stop()

    def run_forever(self, *, max_tasks_per_worker: int | None = None) -> dict[str, Any]:
        """Run all workers concurrently and return aggregated plus per-worker metrics."""
        with ThreadPoolExecutor(
            max_workers=self.concurrency,
            thread_name_prefix="geolink-worker",
        ) as executor:
            futures = [
                executor.submit(service.run_forever, max_tasks=max_tasks_per_worker)
                for service in self.services
            ]
            results = [future.result() for future in futures]

        metric_names = (
            "jobs_completed",
            "jobs_failed",
            "jobs_lease_lost",
            "idle_polls",
            "dispatch_errors",
            "processed_tasks",
        )
        aggregate = {name: sum(int(item.get(name, 0)) for item in results)
                     for name in metric_names}
        aggregate.update({
            "status": "stopped",
            "concurrency": self.concurrency,
            "workers": results,
        })
        return aggregate


def build_default_service() -> WorkerService:
    """Build a safe worker; paid providers require explicit opt-in."""
    database_path = os.getenv("GEOLINK_DB_PATH", "data/geolink_jobs.sqlite3").strip()
    usage_path = os.getenv("GEOLINK_USAGE_DB_PATH", "data/geolink_usage.sqlite3").strip()
    worker_id = os.getenv("GEOLINK_WORKER_ID", "geolink-model-worker").strip()
    provider = os.getenv("GEOLINK_WORKER_PROVIDER", "mock").strip().lower()
    allow_paid = os.getenv("GEOLINK_ALLOW_PAID_CALLS", "").strip().lower() in {
        "1", "true", "yes",
    }

    # Ollama is a separate, explicit local provider. Its gateway rejects non-loopback
    # endpoints and never falls back to a paid/cloud provider when unavailable.
    if provider == "ollama":
        gateway: Any = OllamaGateway()
    elif provider in {"mock", "local", "offline"} or provider in ModelGateway.PROVIDER_DEFAULTS:
        gateway = ModelGateway()
    else:
        raise ValueError("GEOLINK_WORKER_PROVIDER is not a supported provider")

    queue = SQLiteTaskQueue(database_path)
    registry = WorkerRegistry()
    handler = create_model_task_handler(
        gateway,
        default_provider=provider,
        allow_paid_calls=allow_paid,
        usage_ledger=UsageLedger(usage_path),
    )
    registry.register(
        WorkerDefinition(
            worker_id=worker_id,
            name="GeoLink model task worker",
            role="general",
            task_types=("ai.task",),
            capabilities=("provider-neutral-model-task", "durable-queue"),
            model_provider=provider,
        ),
        handler,
    )
    return WorkerService(WorkerDispatcher(queue, registry), worker_id)


def main() -> None:
    service = build_default_service()
    try:
        concurrency = int(os.getenv("GEOLINK_WORKER_CONCURRENCY", "1"))
    except ValueError as exc:
        raise ValueError("GEOLINK_WORKER_CONCURRENCY must be an integer from 1 to 32") from exc
    fleet = WorkerFleet(service, concurrency=concurrency)

    def stop_service(_signum: int, _frame: Any) -> None:
        fleet.request_stop()

    signal.signal(signal.SIGTERM, stop_service)
    signal.signal(signal.SIGINT, stop_service)
    stats = fleet.run_forever()
    print(
        "GeoLink worker stopped: "
        f"completed={stats['jobs_completed']} "
        f"failed={stats['jobs_failed']} "
        f"lease_lost={stats['jobs_lease_lost']} "
        f"dispatch_errors={stats['dispatch_errors']}"
    )


if __name__ == "__main__":
    main()
