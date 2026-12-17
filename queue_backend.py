"""Structural contract shared by local and multi-host task queue backends.

A backend must provide durable idempotent enqueue, fenced leases, deadline-bounded
claims, and atomic terminal transitions. SQLite is a single-host implementation;
PostgreSQL is the shared multi-host implementation.
"""
from __future__ import annotations

from typing import Any, Protocol


class QueueBackend(Protocol):
    def enqueue(self, task_type: str, payload: dict[str, Any], *, idempotency_key: str | None = None,
                max_attempts: int = 3, delay_seconds: float = 0) -> dict[str, Any]: ...
    def claim_next(self, worker_id: str, lease_seconds: float = 60.0,
                   task_types: list[str] | tuple[str, ...] | None = None) -> dict[str, Any] | None: ...
    def heartbeat(self, job_id: str, worker_id: str, lease_seconds: float = 60.0,
                  *, lease_token: str | None = None) -> bool: ...
    def complete(self, job_id: str, worker_id: str, result: Any = None,
                 *, lease_token: str | None = None) -> dict[str, Any]: ...
    def fail(self, job_id: str, worker_id: str, error: str, *, retry_delay_seconds: float = 0,
             retryable: bool = True, lease_token: str | None = None) -> dict[str, Any]: ...
    def get(self, job_id: str) -> dict[str, Any] | None: ...
    def list_jobs(self, limit: int = 100) -> list[dict[str, Any]]: ...
