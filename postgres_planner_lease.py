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


class PlannerLeaseError(RuntimeError):
    """Base error for planner lease operations."""


class PlannerLeaseUnavailable(PlannerLeaseError):
    """Another planner currently owns an unexpired lease."""


class PlannerLeaseLost(PlannerLeaseError):
    """The caller no longer owns the lease or its fencing token is stale."""


class PostgreSQLPlannerLease:
    """Acquire, renew, and release named planner leases using the database clock."""

    def __init__(self, database_url: str, *, engine: Engine | None = None) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
            raise ValueError("PostgreSQLPlannerLease requires a PostgreSQL URL")
        normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1)
        normalized = normalized.replace("postgresql://", "postgresql+psycopg://", 1)
        self.engine = engine or create_engine(normalized, pool_pre_ping=True, future=True)
        self._initialize()

    def _initialize(self) -> None:
        with self.engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_planner_leases (
                    lease_name VARCHAR(160) PRIMARY KEY,
                    owner_id VARCHAR(160) NOT NULL,
                    fencing_token BIGINT NOT NULL CHECK (fencing_token > 0),
                    expires_at DOUBLE PRECISION NOT NULL,
                    updated_at DOUBLE PRECISION NOT NULL
                )
            """))

    @staticmethod
    def _validate_identity(lease_name: str, owner_id: str) -> None:
        if not isinstance(lease_name, str) or not lease_name.strip() or len(lease_name) > 160:
            raise ValueError("lease_name must contain 1-160 characters")
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 160:
            raise ValueError("owner_id must contain 1-160 characters")

    @staticmethod
    def _lease_seconds(value: float) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ValueError("lease_seconds must be a finite number")
        if not 1.0 <= float(value) <= 3600.0:
            raise ValueError("lease_seconds must be between 1 and 3600")
        return float(value)

    @staticmethod
    def _decode(row: Any) -> dict[str, Any]:
        return {
            "lease_name": row["lease_name"],
            "owner_id": row["owner_id"],
            "fencing_token": int(row["fencing_token"]),
            "expires_at": float(row["expires_at"]),
        }

    def acquire(self, lease_name: str, owner_id: str, *, lease_seconds: float = 30.0) -> dict[str, Any]:
        """Acquire an expired/unowned lease; every successful takeover increments fencing."""
        self._validate_identity(lease_name, owner_id)
        duration = self._lease_seconds(lease_seconds)
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            row = conn.execute(text("""
                INSERT INTO geolink_planner_leases
                    (lease_name, owner_id, fencing_token, expires_at, updated_at)
                VALUES (:name, :owner, 1, :expires, :now)
                ON CONFLICT (lease_name) DO UPDATE SET
                    owner_id = EXCLUDED.owner_id,
                    fencing_token = geolink_planner_leases.fencing_token + 1,
                    expires_at = EXCLUDED.expires_at,
                    updated_at = EXCLUDED.updated_at
                WHERE geolink_planner_leases.expires_at <= :now
                RETURNING lease_name, owner_id, fencing_token, expires_at
            """), {"name": lease_name, "owner": owner_id, "expires": now + duration,
                   "now": now}).mappings().first()
            if row is None:
                raise PlannerLeaseUnavailable("planner lease is held by another active owner")
            return self._decode(row)

    def heartbeat(self, lease_name: str, owner_id: str, fencing_token: int,
                  *, lease_seconds: float = 30.0) -> dict[str, Any]:
        """Renew only the currently unexpired owner/token pair."""
        self._validate_identity(lease_name, owner_id)
        duration = self._lease_seconds(lease_seconds)
        if isinstance(fencing_token, bool) or not isinstance(fencing_token, int) or fencing_token < 1:
            raise ValueError("fencing_token must be a positive integer")
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            row = conn.execute(text("""
                UPDATE geolink_planner_leases
                SET expires_at=:expires, updated_at=:now
                WHERE lease_name=:name AND owner_id=:owner AND fencing_token=:token
                  AND expires_at > :now
                RETURNING lease_name, owner_id, fencing_token, expires_at
            """), {"expires": now + duration, "now": now, "name": lease_name,
                   "owner": owner_id, "token": fencing_token}).mappings().first()
            if row is None:
                raise PlannerLeaseLost("planner lease is expired or its fencing token is stale")
            return self._decode(row)

    def assert_current(self, lease_name: str, owner_id: str, fencing_token: int) -> bool:
        """Return true only while the exact owner/token lease remains unexpired."""
        self._validate_identity(lease_name, owner_id)
        if isinstance(fencing_token, bool) or not isinstance(fencing_token, int) or fencing_token < 1:
            raise ValueError("fencing_token must be a positive integer")
        with self.engine.connect() as conn:
            return bool(conn.execute(text("""
                SELECT 1 FROM geolink_planner_leases
                WHERE lease_name=:name AND owner_id=:owner AND fencing_token=:token
                  AND expires_at > EXTRACT(EPOCH FROM clock_timestamp())
            """), {"name": lease_name, "owner": owner_id, "token": fencing_token}).first())

    def release(self, lease_name: str, owner_id: str, fencing_token: int) -> bool:
        """Expire the lease only for its current owner/token; stale owners cannot release it."""
        self._validate_identity(lease_name, owner_id)
        if isinstance(fencing_token, bool) or not isinstance(fencing_token, int) or fencing_token < 1:
            raise ValueError("fencing_token must be a positive integer")
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            result = conn.execute(text("""
                UPDATE geolink_planner_leases SET expires_at=:now, updated_at=:now
                WHERE lease_name=:name AND owner_id=:owner AND fencing_token=:token
                  AND expires_at > :now
            """), {"now": now, "name": lease_name, "owner": owner_id,
                   "token": fencing_token})
            return result.rowcount == 1

    def close(self) -> None:
        """Dispose pooled connections when the control-plane process shuts down."""
        self.engine.dispose()
