"""Structural contracts for durable planning metadata backends.

Planning metadata and task execution queues are separate persistence concerns.
The planner store owns goals, immutable revisions, events, and dispatch mappings;
the queue owns execution leases and authoritative job outcomes.
"""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class PlanningStore(Protocol):
    """Persistence boundary for a continuous planning engine.

    Implementations must provide atomic compare-and-swap revision publication.
    PostgreSQL fencing must be checked in the same transaction as protected writes.
    """

    def create_goal(self, *, goal_id: str, objective: str, team_id: str, run_id: str, plan: dict[str, Any], event_id: str) -> dict[str, Any]: ...
    def get_goal(self, goal_id: str) -> dict[str, Any]: ...
    def publish_revision(self, *, goal_id: str, expected_revision: int, run_id: str, plan: dict[str, Any], status: str, event_id: str, scheduler_name: str, scheduler_owner_id: str, fencing_generation: int, event_type: str = "plan_replanned", details: dict[str, Any] | None = None) -> dict[str, Any]: ...
    def append_event(self, *, event_id: str, goal_id: str, revision: int, event_type: str, details: dict[str, Any]) -> None: ...
    def list_events(self, goal_id: str, *, limit: int = 100) -> list[dict[str, Any]]: ...
    def acquire_scheduler_lease(self, *, scheduler_name: str, owner_id: str, lease_seconds: float = 30) -> dict[str, Any] | None: ...
    def renew_scheduler_lease(self, *, scheduler_name: str, owner_id: str, fencing_generation: int, lease_seconds: float = 30) -> bool: ...
    def release_scheduler_lease(self, *, scheduler_name: str, owner_id: str, fencing_generation: int) -> bool: ...
    def enqueue_outbox(self, *, event_id: str, aggregate_id: str, event_type: str, payload: dict[str, Any]) -> bool: ...
    def claim_outbox(self, *, owner_id: str, limit: int = 20, lease_seconds: float = 30) -> list[dict[str, Any]]: ...
    def mark_outbox_delivered(self, *, event_id: str, owner_id: str, lock_generation: int) -> bool: ...
    def close(self) -> None: ...


def require_planning_store(value: Any) -> PlanningStore:
    """Fail fast when an injected store does not implement the full contract."""
    required = (
        "create_goal", "get_goal", "publish_revision", "append_event",
        "list_events", "acquire_scheduler_lease", "renew_scheduler_lease",
        "release_scheduler_lease", "enqueue_outbox", "claim_outbox",
        "mark_outbox_delivered", "close",
    )
    missing = [name for name in required if not callable(getattr(value, name, None))]
    if missing:
        raise TypeError("planning store is missing required operations: " + ", ".join(missing))
    return value
