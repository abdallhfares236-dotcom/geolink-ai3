"""Authenticated, idempotent bridge from external handoffs to the worker queue.

Authentication and authorization are injected by the hosting application. This
module never treats actor_id as proof of identity and never executes a task.
The handoff journal and queue are separate SQLite databases: retries use a
stable queue idempotency key to recover safely from the enqueue/transition gap.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping
import re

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

    def _resolve_queue_task_type(self, external_task_type: str) -> str:
        queue_task_type = self.route_task_type(external_task_type)
        if (
            not isinstance(queue_task_type, str)
            or not queue_task_type.strip()
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", queue_task_type)
        ):
            raise ValueError("route_task_type must return a safe registered queue task type")
        return queue_task_type

    @staticmethod
    def _queue_payload(parsed: ExternalTaskEnvelope) -> dict[str, Any]:
        return {
            "task_request": parsed.request.to_dict(),
            "external_handoff": {
                "correlation_id": parsed.correlation_id,
                "actor_id": parsed.actor_id,
                "schema_version": parsed.schema_version,
            },
        }

    @classmethod
    def _verify_queue_job(
        cls, job: Mapping[str, Any] | None, parsed: ExternalTaskEnvelope,
        queue_task_type: str,
    ) -> None:
        if (
            not isinstance(job, Mapping)
            or job.get("task_type") != queue_task_type
            or job.get("payload") != cls._queue_payload(parsed)
        ):
            raise HandoffConflict("queue idempotency key conflicts with existing task content")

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

        queue_task_type = self._resolve_queue_task_type(parsed.request.task_type)
        job = self.task_queue.get_by_idempotency_key(
            f"handoff:{parsed.idempotency_key}"
        )
        if job is None:
            return {"ok": True, "handoff": record, "job": None}
        self._verify_queue_job(job, parsed, queue_task_type)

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

        # A replay after successful dispatch must return the original queue job.
        # Treating "dispatched" like "authorized" would reject a valid duplicate;
        # blindly enqueueing again would also obscure whether the original job exists.
        if state == "dispatched":
            if self.authorize(actor_id, parsed.request) is not True:
                raise ExternalHandoffAuthorizationError(
                    "external task authorization is no longer valid"
                )
            queue_task_type = self._resolve_queue_task_type(parsed.request.task_type)
            existing_job = self.task_queue.get_by_idempotency_key(
                f"handoff:{parsed.idempotency_key}"
            )
            if existing_job is None:
                raise HandoffConflict(
                    "dispatched handoff has no matching queue job; manual reconciliation is required"
                )
            self._verify_queue_job(existing_job, parsed, queue_task_type)
            return {
                "ok": True,
                "enqueued": False,
                "handoff": record,
                "job": existing_job,
            }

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
            try:
                record = self.handoff_store.transition(
                    correlation_id,
                    expected_state="received",
                    to_state="authorized",
                    actor_id=actor_id,
                    details={"decision_code": "authorized"},
                )
                state = record["state"]
                authorized_this_call = True
            except HandoffConflict:
                # Another identical submit may have won the compare-and-swap.
                # Re-read durable state and continue only from a recognized state.
                record = self.handoff_store.get(correlation_id)
                state = record["state"]
                if state in {"dispatched", "running"}:
                    queue_task_type = self._resolve_queue_task_type(parsed.request.task_type)
                    existing_job = self.task_queue.get_by_idempotency_key(
                        f"handoff:{parsed.idempotency_key}"
                    )
                    if existing_job is None:
                        raise HandoffConflict(
                            "dispatched handoff has no matching queue job; manual reconciliation is required"
                        )
                    self._verify_queue_job(existing_job, parsed, queue_task_type)
                    return {
                        "ok": True, "enqueued": False,
                        "handoff": record, "job": existing_job,
                    }
                if state in {"completed", "failed", "blocked", "cancelled"}:
                    return {"ok": True, "enqueued": False, "handoff": record, "job": None}
                if state != "authorized":
                    raise
                authorized_this_call = False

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

        queue_task_type = self._resolve_queue_task_type(parsed.request.task_type)
        task_payload = self._queue_payload(parsed)
        queued = self.task_queue.enqueue(
            queue_task_type,
            task_payload,
            idempotency_key=f"handoff:{parsed.idempotency_key}",
            max_attempts=self.max_attempts,
        )
        self._verify_queue_job(queued.get("job"), parsed, queue_task_type)
        try:
            record = self.handoff_store.transition(
                correlation_id,
                expected_state="authorized",
                to_state="dispatched",
                actor_id=actor_id,
                details={"decision_code": "queue_accepted"},
            )
        except HandoffConflict:
            # A concurrent submit or status reconciler may have advanced the
            # journal after the queue's idempotent insert. Verify the exact job
            # and return the durable winner rather than reporting a false failure.
            record = self.handoff_store.get(correlation_id)
            if record["state"] not in {"dispatched", "running", "completed", "failed"}:
                raise
            existing_job = self.task_queue.get_by_idempotency_key(
                f"handoff:{parsed.idempotency_key}"
            )
            if existing_job is None:
                raise HandoffConflict(
                    "handoff advanced but its queue job is missing; manual reconciliation is required"
                )
            self._verify_queue_job(existing_job, parsed, queue_task_type)
            return {
                "ok": True, "enqueued": False,
                "handoff": record, "job": existing_job,
            }
        return {
            "ok": True,
            "enqueued": bool(queued.get("created")),
            "handoff": record,
            "job": queued["job"],
        }
