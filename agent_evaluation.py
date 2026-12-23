"""Evidence-backed evaluation for autonomous agents.

Simulation and self-reported outcomes are deliberately excluded from promotion
statistics. This module is deterministic, dependency-free, and suitable for use
in offline CI before it is wired to a durable PostgreSQL ledger.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from typing import Any, Iterable


EVIDENCE_SOURCES = frozenset({
    "mock_simulation",
    "production_task",
    "unit_test",
    "integration_test",
    "human_review",
})


@dataclass(frozen=True)
class EvaluationEvidence:
    record_id: str
    agent_id: str
    source: str
    passed: bool
    verified: bool
    evidence_ref: str
    observed_at: str


def wilson_lower_bound(successes: int, trials: int, z: float = 1.96) -> float:
    """Return the two-sided Wilson score lower bound for a Bernoulli rate."""
    n = int(trials)
    k = int(successes)
    if n <= 0 or k < 0 or k > n:
        return 0.0
    if not math.isfinite(float(z)) or z <= 0:
        raise ValueError("z must be a finite positive number")
    p = k / n
    z2 = z * z
    denominator = 1.0 + z2 / n
    centre = p + z2 / (2.0 * n)
    margin = z * math.sqrt((p * (1.0 - p) / n) + (z2 / (4.0 * n * n)))
    return round(max(0.0, (centre - margin) / denominator), 6)


class AgentEvaluationLedger:
    """In-memory evidence ledger with idempotent records and conservative gates.

    Durable deployments should persist these immutable records in PostgreSQL.
    The in-memory implementation is intentionally explicit about its scope.
    """

    def __init__(
        self,
        minimum_verified_samples: int = 8,
        minimum_lower_bound: float = 0.65,
    ) -> None:
        self.minimum_verified_samples = max(1, int(minimum_verified_samples))
        self.minimum_lower_bound = min(1.0, max(0.0, float(minimum_lower_bound)))
        self._records: dict[str, EvaluationEvidence] = {}

    def record(
        self,
        *,
        agent_id: str,
        source: str,
        passed: bool,
        verified: bool,
        evidence_ref: str = "",
        record_id: str = "",
        observed_at: str | None = None,
    ) -> EvaluationEvidence:
        clean_agent = str(agent_id or "").strip()
        clean_source = str(source or "").strip().lower()
        clean_ref = str(evidence_ref or "").strip()
        if not clean_agent:
            raise ValueError("agent_id is required")
        if clean_source not in EVIDENCE_SOURCES:
            raise ValueError("unsupported evidence source")
        if verified and not clean_ref:
            raise ValueError("verified evidence requires an evidence_ref")
        timestamp = str(observed_at or datetime.now(timezone.utc).isoformat())
        try:
            parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("observed_at must be an ISO-8601 timestamp") from exc
        if parsed.tzinfo is None:
            raise ValueError("observed_at must include a timezone")
        material = {
            "agent_id": clean_agent,
            "source": clean_source,
            "passed": bool(passed),
            "verified": bool(verified),
            "evidence_ref": clean_ref,
            "observed_at": timestamp,
        }
        identity = str(record_id or hashlib.sha256(
            json.dumps(material, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest())
        candidate = EvaluationEvidence(
            record_id=identity,
            agent_id=clean_agent,
            source=clean_source,
            passed=bool(passed),
            verified=bool(verified),
            evidence_ref=clean_ref,
            observed_at=timestamp,
        )
        existing = self._records.get(identity)
        if existing is not None:
            same_evidence = (
                existing.agent_id == candidate.agent_id
                and existing.source == candidate.source
                and existing.passed == candidate.passed
                and existing.verified == candidate.verified
                and existing.evidence_ref == candidate.evidence_ref
            )
            if not same_evidence:
                raise ValueError("record_id already exists with different evidence")
            # A retry of the same evidence is idempotent; retain the first timestamp.
            return existing
        self._records[identity] = candidate
        return candidate

    def records_for(self, agent_id: str) -> list[EvaluationEvidence]:
        key = str(agent_id or "").strip()
        return sorted(
            (r for r in self._records.values() if r.agent_id == key),
            key=lambda r: (r.observed_at, r.record_id),
        )

    def report(self, agent_id: str) -> dict[str, Any]:
        records = self.records_for(agent_id)
        verified = [
            r for r in records
            if r.verified and r.source != "mock_simulation" and r.evidence_ref
        ]
        successes = sum(1 for r in verified if r.passed)
        failures = len(verified) - successes
        # Beta(2, 2) prior prevents small samples from appearing certain.
        posterior_mean = (successes + 2.0) / (len(verified) + 4.0)
        tests = [r for r in verified if r.source in {"unit_test", "integration_test"}]
        failed_tests = sum(1 for r in tests if not r.passed)
        execution = [r for r in records if r.source in {"production_task", "mock_simulation"}]
        execution_successes = sum(1 for r in execution if r.passed)
        execution_failures = len(execution) - execution_successes
        execution_unverified = [r for r in execution if not r.verified]
        return {
            "agent_id": str(agent_id),
            # Operational telemetry is intentionally separate from verified promotion evidence.
            "observed_execution_samples": len(execution),
            "observed_execution_successes": execution_successes,
            "observed_execution_failures": execution_failures,
            "observed_execution_success_rate": (
                round(execution_successes / len(execution), 6) if execution else None
            ),
            "observed_execution_unverified_samples": len(execution_unverified),
            "verified_samples": len(verified),
            "successes": successes,
            "failures": failures,
            "posterior_mean": round(posterior_mean, 6),
            "wilson_lower_bound_95": wilson_lower_bound(successes, len(verified)),
            "verified_test_records": len(tests),
            "failed_test_records": failed_tests,
            "mock_records_excluded": sum(
                1 for r in records if r.source == "mock_simulation"
            ),
            "unverified_records_excluded": sum(1 for r in records if not r.verified),
            "evidence_record_ids": [r.record_id for r in verified],
        }

    def promotion_decision(self, agent_id: str) -> dict[str, Any]:
        report = self.report(agent_id)
        reasons: list[str] = []
        if report["verified_samples"] < self.minimum_verified_samples:
            reasons.append(
                f"requires at least {self.minimum_verified_samples} verified non-mock samples"
            )
        if report["wilson_lower_bound_95"] < self.minimum_lower_bound:
            reasons.append(
                f"95% Wilson lower bound must be at least {self.minimum_lower_bound:.3f}"
            )
        if report["verified_test_records"] < 1:
            reasons.append("requires at least one verified unit or integration test")
        if report["failed_test_records"] > 0:
            reasons.append("failed verified tests must be resolved")
        return {
            "eligible_for_review": not reasons,
            "automatic_approval": False,
            "reasons": reasons,
            "report": report,
        }

    def export_records(self, agent_id: str) -> list[dict[str, Any]]:
        return [asdict(record) for record in self.records_for(agent_id)]
