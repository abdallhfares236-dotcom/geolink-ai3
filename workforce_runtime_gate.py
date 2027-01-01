"""Fail-closed readiness gate for governed specialist workforce tasks.

The gate composes trusted WorkerRegistry routing with injected authoritative
readers for evaluation, presence, lifecycle and exact task-scoped approval.
It authorizes readiness only; it never claims queue work, calls a model, starts
a process, grants an approval, or activates a worker.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import re
from typing import Any, Callable

from worker_runtime import WorkerRegistry


RecordLoader = Callable[[str], dict[str, Any] | None]
ApprovalVerifier = Callable[[str, str, str], bool]

_TASK_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,160}$")


class WorkforceReadinessError(ValueError):
    """Raised for malformed readiness contracts or unsafe configuration."""


class WorkforceRuntimeGate:
    """Evaluate whether one exact task may be handed to one trusted worker."""

    def __init__(
        self,
        workers: WorkerRegistry,
        evaluation_report_loader: RecordLoader,
        presence_loader: RecordLoader,
        lifecycle_loader: RecordLoader,
        approval_verifier: ApprovalVerifier,
        *,
        minimum_verified_samples: int = 8,
        minimum_wilson_lower_bound: float = 0.65,
    ) -> None:
        if not isinstance(workers, WorkerRegistry):
            raise TypeError("workers must be a WorkerRegistry")
        for name, callback in (
            ("evaluation_report_loader", evaluation_report_loader),
            ("presence_loader", presence_loader),
            ("lifecycle_loader", lifecycle_loader),
            ("approval_verifier", approval_verifier),
        ):
            if not callable(callback):
                raise TypeError(f"{name} must be callable")
        if (isinstance(minimum_verified_samples, bool)
                or not isinstance(minimum_verified_samples, int)
                or not 1 <= minimum_verified_samples <= 10000):
            raise ValueError("minimum_verified_samples must be between 1 and 10000")
        bound = self._finite_float(minimum_wilson_lower_bound)
        if bound is None or not 0.0 <= bound <= 1.0:
            raise ValueError("minimum_wilson_lower_bound must be between 0 and 1")
        self.workers = workers
        self.evaluation_report_loader = evaluation_report_loader
        self.presence_loader = presence_loader
        self.lifecycle_loader = lifecycle_loader
        self.approval_verifier = approval_verifier
        self.minimum_verified_samples = minimum_verified_samples
        self.minimum_wilson_lower_bound = bound

    @staticmethod
    def _finite_float(value: Any) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        try:
            number = float(value)
        except (OverflowError, TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    @staticmethod
    def _parse_timestamp(value: Any) -> datetime | None:
        # PostgreSQL worker-presence stores epoch seconds (DOUBLE PRECISION);
        # ISO-8601 remains accepted for adapter interoperability.
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            try:
                timestamp = float(value)
                if not math.isfinite(timestamp):
                    return None
                return datetime.fromtimestamp(timestamp, tz=timezone.utc)
            except (OverflowError, OSError, TypeError, ValueError):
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
        proposal_id: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Return a deterministic, non-mutating decision for one exact task.

        The injected readers must query authoritative stores. The lifecycle
        reader must verify the complete proposal event chain and return
        {"status": "staging_approved", "chain_valid": True} only when both
        conditions are true. The approval verifier must validate the exact
        task/worker/task-type tuple against the authoritative approval store.
        """
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise WorkforceReadinessError("worker_id is required")
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise WorkforceReadinessError("task_id is invalid")
        if not isinstance(task_type, str) or not task_type.strip():
            raise WorkforceReadinessError("task_type is required")
        lifecycle_key = proposal_id if proposal_id is not None else worker_id
        if not isinstance(lifecycle_key, str) or not _TASK_ID.fullmatch(lifecycle_key):
            raise WorkforceReadinessError("proposal_id is invalid")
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

        evaluation_report = None
        presence = None
        lifecycle = None
        if not blockers:
            try:
                evaluation_report = self.evaluation_report_loader(worker_id)
            except Exception:
                blockers.append("evaluation_ledger_unavailable")
            if not isinstance(evaluation_report, dict) or not evaluation_report:
                blockers.append("evaluation_evidence_unavailable")

            try:
                presence = self.presence_loader(worker_id)
            except Exception:
                blockers.append("worker_presence_unavailable")
            if not isinstance(presence, dict) or not presence:
                blockers.append("worker_presence_unavailable")

            try:
                lifecycle = self.lifecycle_loader(lifecycle_key)
            except Exception:
                blockers.append("workforce_lifecycle_unavailable")
            if not isinstance(lifecycle, dict) or not lifecycle:
                blockers.append("workforce_lifecycle_unavailable")
            elif lifecycle.get("chain_valid") is not True:
                blockers.append("workforce_lifecycle_chain_unverified")
            elif lifecycle.get("status") != "staging_approved":
                blockers.append("workforce_lifecycle_not_staging_approved")

        evaluation_report = evaluation_report if isinstance(evaluation_report, dict) else {}
        presence = presence if isinstance(presence, dict) else {}
        lifecycle = lifecycle if isinstance(lifecycle, dict) else {}

        if evaluation_report:
            if evaluation_report.get("agent_id") != worker_id:
                blockers.append("evaluation_identity_mismatch")
            verified_samples = evaluation_report.get("verified_samples")
            lower_bound = evaluation_report.get("wilson_lower_bound_95")
            verified_tests = evaluation_report.get("verified_test_records")
            failed_tests = evaluation_report.get("failed_test_records")
            if (isinstance(verified_samples, bool) or not isinstance(verified_samples, int)
                    or verified_samples < self.minimum_verified_samples):
                blockers.append("insufficient_verified_non_mock_evidence")
            lower_bound_value = self._finite_float(lower_bound)
            if lower_bound_value is None or lower_bound_value < self.minimum_wilson_lower_bound:
                blockers.append("verified_reliability_below_threshold")
            if isinstance(verified_tests, bool) or not isinstance(verified_tests, int) or verified_tests < 1:
                blockers.append("verified_test_evidence_missing")
            if isinstance(failed_tests, bool) or not isinstance(failed_tests, int) or failed_tests != 0:
                blockers.append("verified_test_failure_present")
        else:
            verified_samples = lower_bound = verified_tests = failed_tests = None

        if presence:
            if presence.get("worker_id") != worker_id:
                blockers.append("worker_presence_identity_mismatch")
            if presence.get("status") != "online":
                blockers.append("worker_not_online")
            expiry = self._parse_timestamp(presence.get("lease_expires_at"))
            if expiry is None:
                blockers.append("worker_presence_lease_invalid")
            elif expiry <= current:
                blockers.append("worker_presence_lease_expired")
        else:
            expiry = None

        # Do not query the approval store for a worker that failed any prior gate.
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
            "proposal_id": lifecycle_key,
            "blockers": list(dict.fromkeys(blockers)),
            "evidence": {
                "verified_samples": verified_samples if isinstance(verified_samples, int) and not isinstance(verified_samples, bool) else None,
                "wilson_lower_bound_95": self._finite_float(lower_bound),
                "verified_test_records": verified_tests if isinstance(verified_tests, int) and not isinstance(verified_tests, bool) else None,
                "failed_test_records": failed_tests if isinstance(failed_tests, int) and not isinstance(failed_tests, bool) else None,
                "presence_lease_expires_at": expiry.isoformat() if expiry else None,
                "lifecycle_status": lifecycle.get("status"),
                "lifecycle_chain_valid": lifecycle.get("chain_valid") is True,
                "approval_verified": approval_valid is True,
            },
            "dispatch_performed": False,
            "worker_activated": False,
            "provider_calls_performed": False,
        }
