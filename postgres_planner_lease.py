"""PostgreSQL-backed exclusive planner leases with monotonic fencing tokens.

This lease primitive coordinates planner ownership across processes and hosts. It does
not make SQLite planning metadata distributed-safe; callers must migrate planner state
to a shared transactional store before enabling multiple active control-plane hosts.
"""
from __future__ import annotations

import math
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from postgres_scheduler_lease import PostgreSQLSchedulerLeaseStore


class PlannerLeaseError(RuntimeError):
    """Base error for planner lease operations."""


class PlannerLeaseUnavailable(PlannerLeaseError):
    """Another planner currently owns an unexpired lease."""


class PlannerLeaseLost(PlannerLeaseError):
    """The caller no longer owns the lease or its fencing token is stale."""


class PostgreSQLPlannerLease:
    """Compatibility facade over the canonical fenced scheduler lease table."""

    def __init__(self, database_url: str, *, engine: Engine | None = None) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
            raise ValueError("PostgreSQLPlannerLease requires a PostgreSQL URL")
        normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1)
        normalized = normalized.replace("postgresql://", "postgresql+psycopg://", 1)
        self._owns_engine = engine is None
        self.engine = (
            engine if engine is not None
            else create_engine(normalized, pool_pre_ping=True, future=True)
        )
        try:
            self._store = PostgreSQLSchedulerLeaseStore(database_url, engine=self.engine)
        except Exception:
            if self._owns_engine:
                self.engine.dispose()
            raise

    @staticmethod
    def _decode(lease: dict[str, Any]) -> dict[str, Any]:
        expiry = lease["lease_expires_at"]
        return {
            "lease_name": lease["scheduler_name"],
            "owner_id": lease["owner_id"],
            "fencing_token": int(lease["fencing_generation"]),
            "expires_at": float(expiry.timestamp()),
        }

    def acquire(self, lease_name: str, owner_id: str, *, lease_seconds: float = 30.0) -> dict[str, Any]:
        self._validate_identity(lease_name, owner_id)
        lease = self._store.acquire(lease_name, owner_id, lease_seconds=lease_seconds)
        if lease is None:
            raise PlannerLeaseUnavailable("planner lease is held by another active owner")
        return self._decode(lease)

    def heartbeat(
        self, lease_name: str, owner_id: str, fencing_token: int,
        *, lease_seconds: float = 30.0,
    ) -> dict[str, Any]:
        self._validate_identity(lease_name, owner_id)
        if isinstance(fencing_token, bool) or not isinstance(fencing_token, int) or fencing_token < 1:
            raise ValueError("fencing_token must be a positive integer")
        lease = self._store.renew(
            lease_name, owner_id, fencing_token, lease_seconds=lease_seconds,
        )
        if lease is None:
            raise PlannerLeaseLost("planner lease is expired or its fencing token is stale")
        return self._decode(lease)

    def assert_current(self, lease_name: str, owner_id: str, fencing_token: int) -> bool:
        self._validate_identity(lease_name, owner_id)
        if isinstance(fencing_token, bool) or not isinstance(fencing_token, int) or fencing_token < 1:
            raise ValueError("fencing_token must be a positive integer")
        return self._store.is_current(lease_name, owner_id, fencing_token)

    def release(self, lease_name: str, owner_id: str, fencing_token: int) -> bool:
        self._validate_identity(lease_name, owner_id)
        if isinstance(fencing_token, bool) or not isinstance(fencing_token, int) or fencing_token < 1:
            raise ValueError("fencing_token must be a positive integer")
        return self._store.release(lease_name, owner_id, fencing_token)

    @staticmethod
    def _validate_identity(lease_name: str, owner_id: str) -> None:
        if not isinstance(lease_name, str) or not lease_name.strip() or len(lease_name) > 120:
            raise ValueError("lease_name must contain 1-120 characters")
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 120:
            raise ValueError("owner_id must contain 1-120 characters")

    def close(self) -> None:
        """Dispose only the engine created and owned by this compatibility facade."""
        if self._owns_engine:
            self.engine.dispose()
