"""Fail-closed readiness gate for governed specialist workforce tasks.

This module composes the trusted WorkerRegistry, verified evaluation reports,
live worker-presence leases, workforce lifecycle approval, and an injected
task-scoped provider-approval verifier. It authorizes readiness only; it never
claims queue work, calls a model, starts a process, grants an approval, or
activates a worker.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import re
from typing import Any, Callable

from worker_runtime import WorkerRegistry


ApprovalVerifier = Callable[[str, str, str], bool]

_TASK_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,160}$")


class WorkforceReadinessError(ValueError):
    """Raised for malformed readiness contracts or unsafe configuration."""


class WorkforceRuntimeGate:
    """Evaluate whether one exact task may be handed to one trusted worker."""

    def __init__(
        self,
        workers: WorkerRegistry,
        approval_verifier: ApprovalVerifier,
        *,
        minimum_verified_samples: int = 8,
        minimum_wilson_lower_bound: float = 0.65,
    ) -> None:
        if not isinstance(workers, WorkerRegistry):
            raise TypeError("workers must be a WorkerRegistry")
        if not callable(approval_verifier):
            raise TypeError("approval_verifier must be callable")
        if (isinstance(minimum_verified_samples, bool)
                or not isinstance(minimum_verified_samples, int)
                or not 1 <= minimum_verified_samples <= 10000):
            raise ValueError("minimum_verified_samples must be between 1 and 10000")
        if (isinstance(minimum_wilson_lower_bound, bool)
                or not isinstance(minimum_wilson_lower_bound, (int, float))
                or not math.isfinite(float(minimum_wilson_lower_bound))
                or not 0.0 <= float(minimum_wilson_lower_bound) <= 1.0):
            raise ValueError("minimum_wilson_lower_bound must be between 0 and 1")
        self.workers = workers
        self.approval_verifier = approval_verifier
        self.minimum_verified_samples = minimum_verified_samples
        self.minimum_wilson_lower_bound = float(minimum_wilson_lower_bound)

    @staticmethod
    def _parse_timestamp(value: Any) -> datetime | None:
        # PostgreSQL worker-presence stores epoch seconds (DOUBLE PRECISION);
        # ISO-8601 remains accepted for adapter/test interoperability.
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            if not math.isfinite(float(value)):
                return None
            try:
                return datetime.fromtimestamp(float(value), tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                return None
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc)

    def assess(
        self,
        *,
        worker_id: str,
        task_id: str,
        task_type: str,
        evaluation_report: dict[str, Any],
        presence: dict[str, Any],
        lifecycle_status: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Return a deterministic, non-mutating decision for one exact task.

        The approval verifier must query the authoritative approval store and
        validate the exact task/worker/task-type tuple. A caller-provided boolean
        or a broad provider-enabled flag is not accepted as approval evidence.
        """
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise WorkforceReadinessError("worker_id is required")
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise WorkforceReadinessError("task_id is invalid")
        if not isinstance(task_type, str) or not task_type.strip():
            raise WorkforceReadinessError("task_type is required")
        if not isinstance(evaluation_report, dict) or not isinstance(presence, dict):
            raise WorkforceReadinessError("evaluation_report and presence must be objects")
        if not isinstance(lifecycle_status, str):
            raise WorkforceReadinessError("lifecycle_status must be a string")
        current = now or datetime.now(timezone.utc)
        if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
            raise WorkforceReadinessError("now must be timezone-aware")
        current = current.astimezone(timezone.utc)

        blockers: list[str] = []
        registered = self.workers.for_task_type(task_type)
        if registered is None:
            blockers.append("trusted_worker_not_registered")
        elif registered.definition.worker_id != worker_id:
            blockers.append("task_type_routes_to_different_worker")

        if lifecycle_status != "staging_approved":
            blockers.append("workforce_lifecycle_not_staging_approved")

        if evaluation_report.get("agent_id") != worker_id:
            blockers.append("evaluation_identity_mismatch")
        verified_samples = evaluation_report.get("verified_samples")
        lower_bound = evaluation_report.get("wilson_lower_bound_95")
        verified_tests = evaluation_report.get("verified_test_records")
        failed_tests = evaluation_report.get("failed_test_records")
        if (isinstance(verified_samples, bool) or not isinstance(verified_samples, int)
                or verified_samples < self.minimum_verified_samples):
            blockers.append("insufficient_verified_non_mock_evidence")
        if (isinstance(lower_bound, bool) or not isinstance(lower_bound, (int, float))
                or not math.isfinite(float(lower_bound))
                or float(lower_bound) < self.minimum_wilson_lower_bound):
            blockers.append("verified_reliability_below_threshold")
        if isinstance(verified_tests, bool) or not isinstance(verified_tests, int) or verified_tests < 1:
            blockers.append("verified_test_evidence_missing")
        if isinstance(failed_tests, bool) or not isinstance(failed_tests, int) or failed_tests != 0:
            blockers.append("verified_test_failure_present")

        if presence.get("worker_id") != worker_id:
            blockers.append("worker_presence_identity_mismatch")
        if presence.get("status") not in {"online", "healthy"}:
            blockers.append("worker_not_online")
        expiry = self._parse_timestamp(presence.get("lease_expires_at"))
        if expiry is None:
            blockers.append("worker_presence_lease_invalid")
        elif expiry <= current:
            blockers.append("worker_presence_lease_expired")

        # Do not query the approval store for an unregistered, unproven, offline,
        # or otherwise ineligible worker. This avoids unnecessary external reads
        # and keeps approval checks at the final boundary for a valid candidate.
        approval_valid = False
        if not blockers:
            try:
                approval_valid = self.approval_verifier(task_id, worker_id, task_type)
            except Exception:
                approval_valid = False
        if approval_valid is not True:
            blockers.append("exact_task_scoped_approval_missing_or_invalid")

        return {
            "status": "ready" if not blockers else "blocked",
            "worker_id": worker_id,
            "task_id": task_id,
            "task_type": task_type,
            "blockers": blockers,
            "evidence": {
                "verified_samples": verified_samples if isinstance(verified_samples, int) and not isinstance(verified_samples, bool) else None,
                "wilson_lower_bound_95": float(lower_bound) if isinstance(lower_bound, (int, float)) and not isinstance(lower_bound, bool) and math.isfinite(float(lower_bound)) else None,
                "verified_test_records": verified_tests if isinstance(verified_tests, int) and not isinstance(verified_tests, bool) else None,
                "failed_test_records": failed_tests if isinstance(failed_tests, int) and not isinstance(failed_tests, bool) else None,
                "presence_lease_expires_at": expiry.isoformat() if expiry else None,
                "lifecycle_status": lifecycle_status,
                "approval_verified": approval_valid is True,
            },
            "dispatch_performed": False,
            "worker_activated": False,
            "provider_calls_performed": False,
        }
