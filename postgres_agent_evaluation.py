"""Append-only PostgreSQL persistence for evidence-backed agent evaluation."""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Callable

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

from agent_evaluation import AgentEvaluationLedger, EvaluationEvidence


class PostgreSQLAgentEvaluationLedger:
    """Durable evidence ledger with idempotent inserts and mutation-blocking triggers.

    The connection string is deployment configuration, never task/model input.
    A dedicated least-privilege database role should be used in production.
    """

    def __init__(
        self,
        database_url: str,
        *,
        engine: Engine | None = None,
        minimum_verified_samples: int = 8,
        minimum_lower_bound: float = 0.65,
        evidence_verifier: Callable[[dict[str, Any]], bool] | None = None,
    ) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        parsed = make_url(database_url)
        if parsed.get_backend_name() != "postgresql":
            raise ValueError("PostgreSQLAgentEvaluationLedger requires PostgreSQL")
        if evidence_verifier is not None and not callable(evidence_verifier):
            raise TypeError("evidence_verifier must be callable")
        self.minimum_verified_samples = max(1, int(minimum_verified_samples))
        self.minimum_lower_bound = min(1.0, max(0.0, float(minimum_lower_bound)))
        self.evidence_verifier = evidence_verifier
        self.engine = engine or create_engine(database_url, pool_pre_ping=True, future=True)
        self._initialize()

    def _initialize(self) -> None:
        ddl = """
        CREATE TABLE IF NOT EXISTS geolink_agent_evaluation_evidence (
            record_id VARCHAR(200) PRIMARY KEY,
            agent_id VARCHAR(120) NOT NULL,
            source VARCHAR(40) NOT NULL CHECK (
                source IN ('mock_simulation','production_task','unit_test','integration_test','human_review')
            ),
            passed BOOLEAN NOT NULL,
            verified BOOLEAN NOT NULL,
            evidence_ref TEXT NOT NULL DEFAULT '',
            observed_at TIMESTAMPTZ NOT NULL,
            CHECK (NOT verified OR length(evidence_ref) > 0)
        )
        """
        function = """
        CREATE OR REPLACE FUNCTION geolink_reject_agent_evidence_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'GeoLink agent evaluation evidence is append-only';
        END;
        $$
        """
        with self.engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('geolink_agent_evaluation_schema_v1'))"))
            conn.execute(text(ddl))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS idx_geolink_agent_evidence_agent_time "
                "ON geolink_agent_evaluation_evidence(agent_id, observed_at, record_id)"
            ))
            conn.execute(text(function))
            conn.execute(text(
                "DROP TRIGGER IF EXISTS geolink_agent_evidence_no_update_delete "
                "ON geolink_agent_evaluation_evidence"
            ))
            conn.execute(text(
                "CREATE TRIGGER geolink_agent_evidence_no_update_delete "
                "BEFORE UPDATE OR DELETE ON geolink_agent_evaluation_evidence "
                "FOR EACH ROW EXECUTE FUNCTION geolink_reject_agent_evidence_mutation()"
            ))
            conn.execute(text(
                "DROP TRIGGER IF EXISTS geolink_agent_evidence_no_truncate "
                "ON geolink_agent_evaluation_evidence"
            ))
            conn.execute(text(
                "CREATE TRIGGER geolink_agent_evidence_no_truncate "
                "BEFORE TRUNCATE ON geolink_agent_evaluation_evidence "
                "FOR EACH STATEMENT EXECUTE FUNCTION geolink_reject_agent_evidence_mutation()"
            ))

    @staticmethod
    def _to_evidence(row: Any) -> EvaluationEvidence:
        observed = row["observed_at"]
        timestamp = observed.isoformat() if isinstance(observed, datetime) else str(observed)
        return EvaluationEvidence(
            record_id=str(row["record_id"]),
            agent_id=str(row["agent_id"]),
            source=str(row["source"]),
            passed=bool(row["passed"]),
            verified=bool(row["verified"]),
            evidence_ref=str(row["evidence_ref"]),
            observed_at=timestamp,
        )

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
        # Reuse the pure ledger's validation and identity semantics.
        validator = AgentEvaluationLedger(
            minimum_verified_samples=self.minimum_verified_samples,
            minimum_lower_bound=self.minimum_lower_bound,
        )
        candidate = validator.record(
            agent_id=agent_id,
            source=source,
            passed=passed,
            verified=verified,
            evidence_ref=evidence_ref,
            record_id=record_id,
            observed_at=observed_at,
        )
        if len(candidate.record_id) > 200 or len(candidate.agent_id) > 120:
            raise ValueError("record_id or agent_id exceeds the PostgreSQL column limit")
        if candidate.verified:
            if self.evidence_verifier is None:
                raise ValueError("verified evidence requires an independent evidence_verifier")
            evidence_payload = {
                "record_id": candidate.record_id,
                "agent_id": candidate.agent_id,
                "source": candidate.source,
                "passed": candidate.passed,
                "verified": candidate.verified,
                "evidence_ref": candidate.evidence_ref,
                "observed_at": candidate.observed_at,
            }
            try:
                independently_verified = self.evidence_verifier(evidence_payload)
            except Exception:
                independently_verified = False
            if independently_verified is not True:
                raise ValueError("evaluation evidence was not independently verified")
        timestamp = datetime.fromisoformat(candidate.observed_at.replace("Z", "+00:00"))
        params = {
            "record_id": candidate.record_id,
            "agent_id": candidate.agent_id,
            "source": candidate.source,
            "passed": candidate.passed,
            "verified": candidate.verified,
            "evidence_ref": candidate.evidence_ref,
            "observed_at": timestamp,
        }
        with self.engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO geolink_agent_evaluation_evidence
                    (record_id, agent_id, source, passed, verified, evidence_ref, observed_at)
                VALUES
                    (:record_id, :agent_id, :source, :passed, :verified, :evidence_ref, :observed_at)
                ON CONFLICT (record_id) DO NOTHING
            """), params)
            row = conn.execute(text("""
                SELECT record_id, agent_id, source, passed, verified, evidence_ref, observed_at
                FROM geolink_agent_evaluation_evidence
                WHERE record_id = :record_id
            """), {"record_id": candidate.record_id}).mappings().one()
        existing = self._to_evidence(row)
        same_evidence = (
            existing.agent_id == candidate.agent_id
            and existing.source == candidate.source
            and existing.passed == candidate.passed
            and existing.verified == candidate.verified
            and existing.evidence_ref == candidate.evidence_ref
        )
        if not same_evidence:
            raise ValueError("record_id already exists with different evidence")
        return existing

    def records_for(self, agent_id: str) -> list[EvaluationEvidence]:
        with self.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT record_id, agent_id, source, passed, verified, evidence_ref, observed_at
                FROM geolink_agent_evaluation_evidence
                WHERE agent_id = :agent_id
                ORDER BY observed_at, record_id
            """), {"agent_id": str(agent_id)}).mappings().all()
        return [self._to_evidence(row) for row in rows]

    def _memory_view(self, agent_id: str) -> AgentEvaluationLedger:
        ledger = AgentEvaluationLedger(
            minimum_verified_samples=self.minimum_verified_samples,
            minimum_lower_bound=self.minimum_lower_bound,
        )
        for record in self.records_for(agent_id):
            ledger.record(
                agent_id=record.agent_id,
                source=record.source,
                passed=record.passed,
                verified=record.verified,
                evidence_ref=record.evidence_ref,
                record_id=record.record_id,
                observed_at=record.observed_at,
            )
        return ledger

    def report(self, agent_id: str) -> dict[str, Any]:
        return self._memory_view(agent_id).report(agent_id)

    def promotion_decision(self, agent_id: str) -> dict[str, Any]:
        return self._memory_view(agent_id).promotion_decision(agent_id)

    def export_records(self, agent_id: str) -> list[dict[str, Any]]:
        return self._memory_view(agent_id).export_records(agent_id)

    def close(self) -> None:
        self.engine.dispose()


def create_agent_evaluation_ledger_from_environment():
    """Use PostgreSQL only when an operator explicitly configures its URL."""
    database_url = os.getenv("GEOLINK_AGENT_EVALUATION_DATABASE_URL", "").strip()
    if not database_url:
        return AgentEvaluationLedger()
    return PostgreSQLAgentEvaluationLedger(database_url)
