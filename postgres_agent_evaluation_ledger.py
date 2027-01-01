"""Durable PostgreSQL evidence ledger for specialist workforce evaluation.

Only trusted test/evaluation services may write records. Promotion reports exclude
mock simulations and unverified outcomes, matching AgentEvaluationLedger semantics.
"""
from __future__ import annotations

from typing import Any, Callable

from sqlalchemy import text
from sqlalchemy.engine import Engine

from agent_evaluation import AgentEvaluationLedger


class PostgreSQLEvaluationLedger:
    def __init__(
        self, engine: Engine, *, minimum_verified_samples: int = 8,
        minimum_lower_bound: float = 0.65,
        evidence_verifier: Callable[[dict[str, Any]], bool] | None = None,
    ) -> None:
        if not isinstance(engine, Engine) or engine.dialect.name != "postgresql":
            raise ValueError("PostgreSQLEvaluationLedger requires a PostgreSQL Engine")
        if evidence_verifier is not None and not callable(evidence_verifier):
            raise TypeError("evidence_verifier must be callable")
        self.engine = engine
        self.minimum_verified_samples = minimum_verified_samples
        self.minimum_lower_bound = minimum_lower_bound
        self.evidence_verifier = evidence_verifier

    def record(
        self, *, agent_id: str, source: str, passed: bool, verified: bool,
        evidence_ref: str = "", record_id: str = "",
        observed_at: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(passed, bool) or not isinstance(verified, bool):
            raise ValueError("passed and verified must be booleans")
        if not isinstance(agent_id, str) or not agent_id.strip() or len(agent_id) > 120:
            raise ValueError("agent_id must contain 1-120 characters")
        if record_id and (not isinstance(record_id, str) or len(record_id) > 160):
            raise ValueError("record_id must contain at most 160 characters")
        # Reuse the canonical validator and identity generation from the policy ledger.
        validator = AgentEvaluationLedger(
            self.minimum_verified_samples, self.minimum_lower_bound
        )
        candidate = validator.record(
            agent_id=agent_id, source=source, passed=passed, verified=verified,
            evidence_ref=evidence_ref, record_id=record_id, observed_at=observed_at,
        )
        payload = {
            "record_id": candidate.record_id,
            "agent_id": candidate.agent_id,
            "source": candidate.source,
            "passed": candidate.passed,
            "verified": candidate.verified,
            "evidence_ref": candidate.evidence_ref,
            "observed_at": candidate.observed_at,
        }
        if candidate.verified:
            if self.evidence_verifier is None:
                raise ValueError("verified evidence requires an independent evidence_verifier")
            try:
                independently_verified = self.evidence_verifier(dict(payload))
            except Exception:
                independently_verified = False
            if independently_verified is not True:
                raise ValueError("evaluation evidence was not independently verified")
        with self.engine.begin() as connection:
            inserted = connection.execute(text("""
                INSERT INTO geolink_agent_evaluation_evidence
                    (record_id,agent_id,source,passed,verified,evidence_ref,observed_at)
                VALUES (:record_id,:agent_id,:source,:passed,:verified,:evidence_ref,:observed_at)
                ON CONFLICT (record_id) DO NOTHING
            """), payload)
            row = connection.execute(text("""
                SELECT agent_id,source,passed,verified,evidence_ref
                FROM geolink_agent_evaluation_evidence WHERE record_id=:record_id
            """), {"record_id": candidate.record_id}).mappings().one()
        if (row["agent_id"] != candidate.agent_id or row["source"] != candidate.source
                or bool(row["passed"]) is not candidate.passed
                or bool(row["verified"]) is not candidate.verified
                or row["evidence_ref"] != candidate.evidence_ref):
            raise ValueError("record_id already exists with different evidence")
        return {"record_id": candidate.record_id, "stored": True, "replayed": inserted.rowcount == 0}

    def report(self, agent_id: str) -> dict[str, Any]:
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ValueError("agent_id is required")
        with self.engine.connect() as connection:
            rows = connection.execute(text("""
                SELECT record_id,agent_id,source,passed,verified,evidence_ref,observed_at
                FROM geolink_agent_evaluation_evidence
                WHERE agent_id=:agent_id
                ORDER BY observed_at,record_id
            """), {"agent_id": agent_id}).mappings().all()
        ledger = AgentEvaluationLedger(
            self.minimum_verified_samples, self.minimum_lower_bound
        )
        for row in rows:
            ledger.record(
                agent_id=row["agent_id"], source=row["source"],
                passed=bool(row["passed"]), verified=bool(row["verified"]),
                evidence_ref=row["evidence_ref"], record_id=row["record_id"],
                observed_at=row["observed_at"],
            )
        return ledger.report(agent_id)

    def promotion_decision(self, agent_id: str) -> dict[str, Any]:
        report = self.report(agent_id)
        reasons: list[str] = []
        if report["verified_samples"] < self.minimum_verified_samples:
            reasons.append("insufficient_verified_non_mock_samples")
        if report["wilson_lower_bound_95"] < self.minimum_lower_bound:
            reasons.append("verified_reliability_below_threshold")
        if report["verified_test_records"] < 1:
            reasons.append("verified_test_evidence_missing")
        if report["failed_test_records"] > 0:
            reasons.append("verified_test_failure_present")
        return {
            "eligible_for_review": not reasons,
            "automatic_approval": False,
            "reasons": reasons,
            "report": report,
        }
