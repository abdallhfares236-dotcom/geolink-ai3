"""Read-only PostgreSQL adapters for the governed workforce readiness gate.

No schema initialization or migration is performed here. Every database read is
bounded and read-only; schema ownership remains an operator responsibility.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from sqlalchemy import text
from sqlalchemy.engine import Engine

from agent_evaluation import AgentEvaluationLedger
from workforce_lifecycle import WorkforceLifecycleStore
from workforce_runtime_gate import WorkforceRuntimeGate
from worker_runtime import WorkerRegistry


ProposalIdResolver = Callable[[str], str | None]
ApprovalVerifier = Callable[[str, str, str], bool]


class PostgreSQLWorkforceReadinessAdapters:
    """Bind authoritative PostgreSQL evidence stores to WorkforceRuntimeGate."""

    def __init__(
        self,
        engine: Engine,
        lifecycle_store: WorkforceLifecycleStore,
        proposal_id_resolver: ProposalIdResolver,
        approval_verifier: ApprovalVerifier,
        *,
        minimum_verified_samples: int = 8,
        minimum_wilson_lower_bound: float = 0.65,
    ) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("engine must be a SQLAlchemy Engine")
        if not isinstance(lifecycle_store, WorkforceLifecycleStore):
            raise TypeError("lifecycle_store must be a WorkforceLifecycleStore")
        if not callable(proposal_id_resolver):
            raise TypeError("proposal_id_resolver must be callable")
        if not callable(approval_verifier):
            raise TypeError("approval_verifier must be callable")
        self.engine = engine
        self.lifecycle_store = lifecycle_store
        self.proposal_id_resolver = proposal_id_resolver
        self.approval_verifier = approval_verifier
        self.minimum_verified_samples = minimum_verified_samples
        self.minimum_wilson_lower_bound = minimum_wilson_lower_bound

    def _read(self, statement: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        """Run one bounded SELECT in a read-only transaction on PostgreSQL."""
        with self.engine.connect() as connection:
            with connection.begin():
                if self.engine.dialect.name == "postgresql":
                    connection.execute(text("SET TRANSACTION READ ONLY"))
                    connection.execute(text("SET LOCAL statement_timeout = '5s'"))
                rows = connection.execute(text(statement), params).mappings().all()
        return [dict(row) for row in rows]

    def evaluation_report(self, worker_id: str) -> dict[str, Any] | None:
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id is required")
        rows = self._read(
            """
            SELECT record_id, agent_id, source, passed, verified, evidence_ref, observed_at
            FROM geolink_agent_evaluation_evidence
            WHERE agent_id=:worker_id
            ORDER BY observed_at, record_id
            """,
            {"worker_id": worker_id},
        )
        if not rows:
            return None
        ledger = AgentEvaluationLedger(
            minimum_verified_samples=self.minimum_verified_samples,
            minimum_lower_bound=self.minimum_wilson_lower_bound,
        )
        for row in rows:
            observed_at = row["observed_at"]
            timestamp = observed_at.isoformat() if isinstance(observed_at, datetime) else str(observed_at)
            ledger.record(
                agent_id=str(row["agent_id"]),
                source=str(row["source"]),
                passed=bool(row["passed"]),
                verified=bool(row["verified"]),
                evidence_ref=str(row["evidence_ref"] or ""),
                record_id=str(row["record_id"]),
                observed_at=timestamp,
            )
        return ledger.report(worker_id)

    def worker_presence(self, worker_id: str) -> dict[str, Any] | None:
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id is required")
        lease_clause = (
            " AND lease_expires_at > EXTRACT(EPOCH FROM clock_timestamp())"
            if self.engine.dialect.name == "postgresql" else ""
        )
        rows = self._read(
            """
            SELECT worker_id, status, lease_expires_at
            FROM geolink_worker_presence
            WHERE worker_id=:worker_id
              AND status='online'
            """ + lease_clause + """
            ORDER BY last_seen_at DESC, instance_id ASC
            LIMIT 1
            """,
            {"worker_id": worker_id},
        )
        if not rows:
            return None
        row = rows[0]
        return {
            "worker_id": str(row["worker_id"]),
            "status": str(row["status"]),
            "lease_expires_at": float(row["lease_expires_at"]),
        }

    def workforce_lifecycle(self, worker_id: str) -> dict[str, Any] | None:
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id is required")
        proposal_id = self.proposal_id_resolver(worker_id)
        if not isinstance(proposal_id, str) or not proposal_id.strip():
            return None
        verification = self.lifecycle_store.verify_chain(proposal_id)
        return {
            "proposal_id": proposal_id,
            "status": verification.get("status"),
            "chain_valid": verification.get("valid") is True and verification.get("complete") is True,
        }

    def create_gate(self, workers: WorkerRegistry) -> WorkforceRuntimeGate:
        """Create a gate wired to these read-only stores and the exact approval verifier."""
        return WorkforceRuntimeGate(
            workers,
            self.evaluation_report,
            self.worker_presence,
            self.workforce_lifecycle,
            self.approval_verifier,
            minimum_verified_samples=self.minimum_verified_samples,
            minimum_wilson_lower_bound=self.minimum_wilson_lower_bound,
        )
