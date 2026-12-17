"""Authenticated, idempotent bridge from external handoffs to the worker queue.

Authentication and authorization are injected by the hosting application. This
module never treats actor_id as proof of identity and never executes a task.
The handoff journal and queue are separate SQLite databases: retries use a
stable queue idempotency key to recover safely from the enqueue/transition gap.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping

from external_handoff_store import ExternalHandoffStore, HandoffConflict
from external_task_protocol import ExternalTaskEnvelope, validate_external_task
from task_queue import SQLiteTaskQueue


class ExternalHandoffAuthorizationError(PermissionError):
    """Raised when the caller is not authenticated or not authorized."""


class ExternalHandoffQueueBridge:
    """Validate, authorize, journal, and enqueue external tasks idempotently by key.

    This provides idempotent queue submission, not exactly-once execution. The
    worker queue remains single-host SQLite and task handlers must still be
    idempotent for external side effects.
    """

    def __init__(
        self,
        handoff_store: ExternalHandoffStore,
        task_queue: SQLiteTaskQueue,
        *,
        authenticate: Callable[[str], bool],
        authorize: Callable[[str, Any], bool],
        route_task_type: Callable[[str], str],
        max_attempts: int = 3,
    ) -> None:
        if not isinstance(handoff_store, ExternalHandoffStore):
            raise TypeError("handoff_store must be an ExternalHandoffStore")
        if not isinstance(task_queue, SQLiteTaskQueue):
            raise TypeError("task_queue must be a SQLiteTaskQueue")
        if not callable(authenticate) or not callable(authorize) or not callable(route_task_type):
            raise TypeError("authenticate, authorize, and route_task_type must be callable")
        if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20")
        self.handoff_store = handoff_store
        self.task_queue = task_queue
        self.authenticate = authenticate
        self.authorize = authorize
        self.route_task_type = route_task_type
        self.max_attempts = max_attempts

    def refresh_status(
        self,
        envelope: ExternalTaskEnvelope | Mapping[str, Any],
        *,
        authenticated_actor_id: str,
    ) -> dict[str, Any]:
        """Reconcile the handoff journal with the authoritative worker queue record."""
        parsed = validate_external_task(envelope)
        if not isinstance(authenticated_actor_id, str) or not authenticated_actor_id.strip():
            raise ExternalHandoffAuthorizationError("a trusted authenticated actor identity is required")
        if authenticated_actor_id != parsed.actor_id:
            raise ExternalHandoffAuthorizationError("envelope actor does not match authenticated transport identity")
        if self.authenticate(authenticated_actor_id) is not True:
            raise ExternalHandoffAuthorizationError("external actor authentication denied")
        if self.authorize(authenticated_actor_id, parsed.request) is not True:
            raise ExternalHandoffAuthorizationError("external task status access is not authorized")

        record = self.handoff_store.receive(parsed)
        state = record["state"]
        if state in {"completed", "failed", "blocked", "cancelled"}:
            return {"ok": True, "handoff": record, "job": None}

        job = self.task_queue.get_by_idempotency_key(
            f"handoff:{parsed.idempotency_key}"
        )
        if job is None:
            return {"ok": True, "handoff": record, "job": None}

        queue_status = job.get("status")
        if state == "authorized":
            # Recover the crash window where queue insertion committed but the
            # handoff journal did not yet record dispatch.
            record = self.handoff_store.transition(
                parsed.correlation_id,
                expected_state="authorized",
                to_state="dispatched",
                actor_id=authenticated_actor_id,
                details={"decision_code": "queue_dispatch_recovered"},
            )
            state = record["state"]

        target_state = None
        if queue_status == "running" and state == "dispatched":
            target_state = "running"
        elif queue_status == "completed" and state in {"dispatched", "running"}:
            target_state = "completed"
        elif queue_status == "failed" and state in {"dispatched", "running"}:
            target_state = "failed"

        if target_state is not None:
            record = self.handoff_store.transition(
                parsed.correlation_id,
                expected_state=state,
                to_state=target_state,
                actor_id=authenticated_actor_id,
                details={"decision_code": f"queue_{target_state}"},
            )
        return {"ok": True, "handoff": record, "job": job}

    def submit(
        self,
        envelope: ExternalTaskEnvelope | Mapping[str, Any],
        *,
        authenticated_actor_id: str,
    ) -> dict[str, Any]:
        parsed = validate_external_task(envelope)
        if not isinstance(authenticated_actor_id, str) or not authenticated_actor_id.strip():
            raise ExternalHandoffAuthorizationError("a trusted authenticated actor identity is required")
        if authenticated_actor_id != parsed.actor_id:
            raise ExternalHandoffAuthorizationError("envelope actor does not match authenticated transport identity")
        if self.authenticate(authenticated_actor_id) is not True:
            raise ExternalHandoffAuthorizationError("external actor authentication denied")

        record = self.handoff_store.receive(parsed)
        correlation_id = parsed.correlation_id
        actor_id = parsed.actor_id
        state = record["state"]
        authorized_this_call = False

        # A previous submission may have committed the queue insert but crashed
        # before recording "dispatched". Re-enqueue with the same key to recover.
        if state in {"completed", "failed", "blocked", "cancelled", "running"}:
            return {"ok": True, "enqueued": False, "handoff": record, "job": None}

        if state == "received":
            if self.authorize(actor_id, parsed.request) is not True:
                blocked = self.handoff_store.transition(
                    correlation_id,
                    expected_state="received",
                    to_state="blocked",
                    actor_id=actor_id,
                    details={"reason_code": "authorization_denied"},
                )
                raise ExternalHandoffAuthorizationError(
                    f"external task authorization denied; handoff state is {blocked['state']}"
                )
            record = self.handoff_store.transition(
                correlation_id,
                expected_state="received",
                to_state="authorized",
                actor_id=actor_id,
                details={"decision_code": "authorized"},
            )
            state = record["state"]
            authorized_this_call = True

        if state != "authorized":
            raise HandoffConflict("handoff is not in a dispatchable state")

        # Re-check task authorization on retries. Authentication was already
        # bound to the trusted transport identity at the start of this call.
        if not authorized_this_call and self.authorize(actor_id, parsed.request) is not True:
            blocked = self.handoff_store.transition(
                correlation_id,
                expected_state="authorized",
                to_state="blocked",
                actor_id=actor_id,
                details={"reason_code": "authorization_revoked"},
            )
            raise ExternalHandoffAuthorizationError(
                f"external task authorization is no longer valid; handoff state is {blocked['state']}"
            )

        queue_task_type = self.route_task_type(parsed.request.task_type)
        if (
            not isinstance(queue_task_type, str)
            or not queue_task_type.strip()
            or len(queue_task_type) > 100
            or any(not (char.isalnum() or char in "._-") for char in queue_task_type)
        ):
            raise ValueError("route_task_type must return a safe registered queue task type")

        queued = self.task_queue.enqueue(
            queue_task_type,
            {
                "task_request": parsed.request.to_dict(),
                "external_handoff": {
                    "correlation_id": correlation_id,
                    "actor_id": actor_id,
                    "schema_version": parsed.schema_version,
                },
            },
            idempotency_key=f"handoff:{parsed.idempotency_key}",
            max_attempts=self.max_attempts,
        )
        record = self.handoff_store.transition(
            correlation_id,
            expected_state="authorized",
            to_state="dispatched",
            actor_id=actor_id,
            details={"decision_code": "queue_accepted"},
        )
        return {
            "ok": True,
            "enqueued": bool(queued.get("created")),
            "handoff": record,
            "job": queued["job"],
        }
