"""Read-only PostgreSQL adapters for governed workforce readiness.

This module joins the policy gate to the operator-managed lifecycle,
worker-presence, task-approval and durable evaluation-evidence tables. A custom
evaluation reader may be injected for a separately verified deployment ledger.
"""
from __future__ import annotations

import json
import math
from typing import Any, Callable

from sqlalchemy import text
from sqlalchemy.engine import Engine

from workforce_lifecycle import WorkforceLifecycleStore
from postgres_agent_evaluation_ledger import PostgreSQLEvaluationLedger
from worker_runtime import WorkerRegistry
from workforce_runtime_gate import WorkforceRuntimeGate


EvaluationReportLoader = Callable[[str], dict[str, Any] | None]


class PostgreSQLWorkforceReadinessAdapters:
    """Authoritative read-only adapters for three PostgreSQL workforce stores."""

    def __init__(
        self,
        engine: Engine,
        lifecycle_store: WorkforceLifecycleStore,
        evaluation_report_loader: EvaluationReportLoader | None = None,
        evaluation_evidence_verifier: Callable[[dict[str, Any]], bool] | None = None,
    ) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("engine must be a SQLAlchemy Engine")
        if engine.dialect.name != "postgresql":
            raise ValueError("workforce readiness adapters require PostgreSQL")
        if not isinstance(lifecycle_store, WorkforceLifecycleStore):
            raise TypeError("lifecycle_store must be a WorkforceLifecycleStore")
        if lifecycle_store.engine is not engine:
            raise ValueError("lifecycle store and adapters must share the same engine")
        if evaluation_report_loader is not None and not callable(evaluation_report_loader):
            raise TypeError("evaluation_report_loader must be callable")
        self.engine = engine
        self.lifecycle_store = lifecycle_store
        self.evaluation_ledger = PostgreSQLEvaluationLedger(
            engine, evidence_verifier=evaluation_evidence_verifier
        )
        self.evaluation_report_loader = evaluation_report_loader or self.evaluation_ledger.report

    def evaluation_report(self, worker_id: str) -> dict[str, Any] | None:
        """Delegate to the deployment's authoritative evaluation evidence reader."""
        report = self.evaluation_report_loader(worker_id)
        return report if isinstance(report, dict) else None

    def worker_presence(
        self, worker_id: str, *, workers: WorkerRegistry | None = None,
    ) -> dict[str, Any] | None:
        """Resolve a specialist route to a live host presence advertising that route.

        WorkerService publishes one host-level presence row containing the union
        of its registered task types. When a registry is supplied, bind the
        specialist identity to a live presence row whose advertised routes
        contain every task type assigned to that specialist.
        """
        if workers is None:
            with self.engine.connect() as connection:
                row = connection.execute(text("""
                    SELECT worker_id, status, lease_expires_at
                    FROM geolink_worker_presence
                    WHERE worker_id=:worker_id
                    ORDER BY last_seen_at DESC, instance_id ASC
                    LIMIT 1
                """), {"worker_id": worker_id}).mappings().first()
            return dict(row) if row is not None else None

        registered = workers.get(worker_id)
        if registered is None:
            return None
        required_routes = set(registered.definition.task_types)
        with self.engine.connect() as connection:
            rows = connection.execute(text("""
                SELECT worker_id, status, lease_expires_at, task_types_json
                FROM geolink_worker_presence
                WHERE status='online'
                  AND lease_expires_at > EXTRACT(EPOCH FROM clock_timestamp())
                ORDER BY last_seen_at DESC, instance_id ASC
                LIMIT 100
            """)).mappings().all()
        for row in rows:
            try:
                advertised_routes = json.loads(row["task_types_json"])
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if (isinstance(advertised_routes, list)
                    and required_routes.issubset(set(advertised_routes))):
                return {
                    "worker_id": worker_id,
                    "instance_worker_id": row["worker_id"],
                    "status": row["status"],
                    "lease_expires_at": row["lease_expires_at"],
                }
        return None

    def workforce_lifecycle(self, proposal_id: str) -> dict[str, Any] | None:
        """Verify the complete proposal event chain and its stored lifecycle head."""
        result = self.lifecycle_store.verify_chain(proposal_id)
        if not isinstance(result, dict):
            return None
        return {
            "status": result.get("status"),
            "chain_valid": result.get("valid") is True and result.get("complete") is True,
            "verified_events": result.get("verified_events"),
            "total_events": result.get("total_events"),
            "reason": result.get("reason"),
        }

    def exact_task_approval(
        self, task_id: str, worker_id: str, task_type: str
    ) -> bool:
        """Verify a live free-only approval and exact queued task route.

        The approval schema is task-scoped, not worker-scoped. Worker identity is
        therefore established by the gate's trusted WorkerRegistry route; this
        query independently binds the same task ID to the persisted task type.
        """
        if not all(isinstance(value, str) and value.strip()
                   for value in (task_id, worker_id, task_type)):
            return False
        with self.engine.connect() as connection:
            row = connection.execute(text("""
                SELECT j.task_type, j.status AS task_status, j.lease_owner, j.lease_until,
                       a.status, a.allowed_providers_json, a.allowed_models_json,
                       a.allow_paid_calls, a.allow_free_calls, a.expires_at,
                       j.payload_json::jsonb #>> '{task_request,model_name}' AS task_model,
                       EXTRACT(EPOCH FROM clock_timestamp()) AS now_epoch
                FROM geolink_jobs AS j
                JOIN geolink_provider_approvals AS a
                  ON a.task_id=j.payload_json::jsonb #>> '{task_request,task_id}'
                WHERE a.task_id=:task_id
                LIMIT 1
            """), {"task_id": task_id}).mappings().first()
        if (row is None or row["task_type"] != task_type
                or row["task_status"] not in {"queued", "running"}):
            return False
        if row["status"] != "approved" or bool(row["allow_paid_calls"]) is True:
            return False
        if bool(row["allow_free_calls"]) is not True:
            return False
        try:
            providers = json.loads(row["allowed_providers_json"])
            models = json.loads(row["allowed_models_json"])
            expires_at = float(row["expires_at"])
            now_epoch = float(row["now_epoch"])
            task_model = row["task_model"]
            lease_until = float(row["lease_until"]) if row["task_status"] == "running" else None
            lease_owner = row["lease_owner"]
        except (TypeError, ValueError, json.JSONDecodeError, OverflowError):
            return False
        return (
            math.isfinite(expires_at)
            and math.isfinite(now_epoch)
            and isinstance(providers, list)
            and providers == ["openrouter"]
            and isinstance(models, list)
            and isinstance(task_model, str)
            and task_model in models
            and task_model.endswith(":free")
            and task_model != "explicit-model:free"
            and expires_at > now_epoch
            and (
                row["task_status"] == "queued"
                or (
                    row["task_status"] == "running"
                    and isinstance(lease_owner, str) and bool(lease_owner.strip())
                    and lease_until is not None and math.isfinite(lease_until)
                    and lease_until > now_epoch
                )
            )
        )

    def gate_callbacks(self) -> tuple[Callable[..., Any], ...]:
        """Return callbacks in WorkforceRuntimeGate constructor order."""
        return (
            self.evaluation_report,
            self.worker_presence,
            self.workforce_lifecycle,
            self.exact_task_approval,
        )

    def create_gate(
        self,
        workers: WorkerRegistry,
        *,
        minimum_verified_samples: int = 8,
        minimum_wilson_lower_bound: float = 0.65,
    ) -> WorkforceRuntimeGate:
        """Compose the production PostgreSQL readers with a trusted code registry."""
        callbacks = self.gate_callbacks()
        callbacks = (
            callbacks[0],
            lambda worker_id: self.worker_presence(worker_id, workers=workers),
            callbacks[2],
            callbacks[3],
        )
        return WorkforceRuntimeGate(
            workers,
            *callbacks,
            minimum_verified_samples=minimum_verified_samples,
            minimum_wilson_lower_bound=minimum_wilson_lower_bound,
        )
