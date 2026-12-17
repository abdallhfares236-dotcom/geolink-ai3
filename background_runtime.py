"""Supervise GeoLink's durable worker and continuous planner in one process.

The supervisor coordinates lifecycle only. Durable jobs and plans remain owned by
the queue and planning engine; this class does not create workers, plans, or provider
approvals. Use an external process manager to restart the process after host failure.
"""
from __future__ import annotations

import threading
import time
from typing import Any


class BackgroundRuntimeError(RuntimeError):
    """Raised for invalid supervisor configuration or lifecycle transitions."""


class BackgroundRuntime:
    """Run one planning loop and one or more worker services concurrently.

    The planner must be a single instance when its metadata store is SQLite.
    Worker services may be replicated across hosts when backed by PostgreSQL.
    """

    def __init__(
        self,
        worker_service: Any,
        planning_service: Any,
        *,
        join_timeout_seconds: float = 30.0,
    ) -> None:
        for label, service in (
            ("worker_service", worker_service),
            ("planning_service", planning_service),
        ):
            if not callable(getattr(service, "run_forever", None)):
                raise TypeError(f"{label} must expose run_forever")
            if not callable(getattr(service, "request_stop", None)):
                raise TypeError(f"{label} must expose request_stop")
        if (
            isinstance(join_timeout_seconds, bool)
            or not isinstance(join_timeout_seconds, (int, float))
            or not 0.1 <= float(join_timeout_seconds) <= 600.0
        ):
            raise ValueError("join_timeout_seconds must be between 0.1 and 600")
        self.worker_service = worker_service
        self.planning_service = planning_service
        self.join_timeout_seconds = float(join_timeout_seconds)
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._threads: dict[str, threading.Thread] = {}
        self._results: dict[str, dict[str, Any]] = {}
        self._errors: dict[str, str] = {}
        self._started_at: float | None = None
        self._stopped_at: float | None = None
        self._running = False
        self._shutdown_timed_out = False

    def _request_component_stop(self) -> None:
        for service in (self.worker_service, self.planning_service):
            try:
                service.request_stop()
            except Exception as exc:
                with self._lock:
                    self._errors.setdefault("shutdown", type(exc).__name__)

    def request_stop(self) -> None:
        """Request graceful stop; active handlers finish according to worker policy."""
        with self._lock:
            if not self._running:
                raise BackgroundRuntimeError("runtime is not running")
            self._stop_event.set()
        self._request_component_stop()

    def _run_component(self, name: str, service: Any) -> None:
        try:
            result = service.run_forever()
            safe_fields = {
                "status", "cycles", "processed_goals", "completed_goals",
                "blocked_goals", "errors", "worker_id", "jobs_completed",
                "jobs_failed", "jobs_lease_lost", "idle_polls",
                "dispatch_errors", "processed_tasks", "duration_seconds",
            }
            safe_result = (
                {key: value for key, value in result.items()
                 if key in safe_fields and isinstance(value, (str, int, float, bool, type(None)))}
                if isinstance(result, dict)
                else {"result_type": type(result).__name__}
            )
            with self._lock:
                self._results[name] = safe_result
                unexpected = not self._stop_event.is_set()
                if unexpected:
                    self._errors.setdefault(name, "ServiceExitedUnexpectedly")
            if unexpected:
                self._stop_event.set()
                self._request_component_stop()
        except Exception as exc:
            with self._lock:
                self._errors[name] = type(exc).__name__
            self._stop_event.set()
            self._request_component_stop()

    def health_snapshot(self) -> dict[str, Any]:
        """Return a secret-free in-memory health snapshot."""
        with self._lock:
            if not self._running and self._started_at is None:
                status = "not_started"
            elif self._shutdown_timed_out:
                status = "shutdown_timed_out"
            elif self._running and not self._stop_event.is_set():
                status = "running"
            elif self._running:
                status = "stopping"
            elif self._errors:
                status = "failed"
            else:
                status = "stopped"
            return {
                "runtime": "geolink_background_runtime",
                "status": status,
                "started_at": self._started_at,
                "stopped_at": self._stopped_at,
                "components": {
                    name: {
                        "alive": thread.is_alive(),
                        "result": self._results.get(name),
                        "error_type": self._errors.get(name),
                    }
                    for name, thread in self._threads.items()
                },
                "shutdown_timed_out": self._shutdown_timed_out,
            }

    def run_forever(self) -> dict[str, Any]:
        """Start planner and worker loops, then supervise them until stopped."""
        with self._lock:
            if self._running or self._started_at is not None:
                raise BackgroundRuntimeError("runtime instances can only be started once")
            self._running = True
            self._started_at = time.time()
            self._threads = {
                "planner": threading.Thread(
                    target=self._run_component,
                    args=("planner", self.planning_service),
                    name="geolink-planner",
                    daemon=False,
                ),
                "worker": threading.Thread(
                    target=self._run_component,
                    args=("worker", self.worker_service),
                    name="geolink-worker",
                    daemon=False,
                ),
            }
        for thread in self._threads.values():
            thread.start()

        deadline = None
        while any(thread.is_alive() for thread in self._threads.values()):
            if self._stop_event.is_set() and deadline is None:
                deadline = time.monotonic() + self.join_timeout_seconds
            for thread in self._threads.values():
                thread.join(timeout=0.1)
            if deadline is not None and time.monotonic() >= deadline:
                self._shutdown_timed_out = True
                self._request_component_stop()
                break

        for thread in self._threads.values():
            if thread.is_alive():
                thread.join(timeout=0.05)

        all_threads_stopped = not any(thread.is_alive() for thread in self._threads.values())
        if all_threads_stopped:
            close = getattr(self.worker_service, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as exc:
                    with self._lock:
                        self._errors.setdefault("worker_close", type(exc).__name__)

        with self._lock:
            self._running = any(thread.is_alive() for thread in self._threads.values())
            self._stopped_at = time.time() if not self._running else None
        return self.health_snapshot()
