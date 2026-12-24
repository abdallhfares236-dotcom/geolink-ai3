"""Database-clock scheduler leases using the institutional canonical schema.

The table contract is shared with PostgreSQLInstitutionalStateStore:
owner_id is never NULL, fencing_generation is positive, and lease expiry is
represented by lease_expires_at. Every expired lease acquisition advances the
generation, including reacquisition by the same process identity.
"""
from __future__ import annotations

import math
import re
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")


class PostgreSQLSchedulerLeaseStore:
    """Shared scheduler ownership primitive for independent control-plane hosts."""

    def __init__(self, database_url: str, *, engine: Engine | None = None) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if not database_url.startswith(
            ("postgresql://", "postgresql+psycopg://", "postgres://")
        ):
            raise ValueError("PostgreSQLSchedulerLeaseStore requires a PostgreSQL URL")
        normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace(
            "postgresql://", "postgresql+psycopg://", 1
        )
        self._owns_engine = engine is None
        self.engine = (
            engine if engine is not None
            else create_engine(normalized, pool_pre_ping=True, future=True)
        )
        try:
            self._initialize()
        except Exception:
            if self._owns_engine:
                self.engine.dispose()
            raise

    def _initialize(self) -> None:
        # Keep this definition byte-for-byte compatible in column names and
        # constraints with PostgreSQLInstitutionalStateStore.
        with self.engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_scheduler_leases (
                    scheduler_name VARCHAR(120) PRIMARY KEY,
                    owner_id VARCHAR(120) NOT NULL,
                    fencing_generation BIGINT NOT NULL,
                    lease_expires_at TIMESTAMPTZ NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                    CHECK (fencing_generation > 0)
                )
            """))

    @staticmethod
    def _identifier(value: Any, name: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{name} must be a valid identifier")
        return value

    @staticmethod
    def _duration(value: Any) -> float:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            or not 1 <= float(value) <= 300
        ):
            raise ValueError("lease_seconds must be a finite number between 1 and 300")
        return float(value)

    @staticmethod
    def _generation(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError("fencing_generation must be a positive integer")
        return value

    @staticmethod
    def _decode(row: Any) -> dict[str, Any]:
        # Preserve legacy read aliases while exposing the canonical DB fields.
        return {
            "scheduler_name": row["scheduler_name"],
            "owner_id": row["owner_id"],
            "fencing_generation": int(row["fencing_generation"]),
            "lease_expires_at": row["lease_expires_at"],
            "updated_at": row["updated_at"],
            "lease_until": row["lease_expires_at"],
            "heartbeat_at": row["updated_at"],
        }

    def acquire(
        self, scheduler_name: str, owner_id: str, *, lease_seconds: float = 30.0
    ) -> dict[str, Any] | None:
        name = self._identifier(scheduler_name, "scheduler_name")
        owner = self._identifier(owner_id, "owner_id")
        duration = self._duration(lease_seconds)
        with self.engine.begin() as conn:
            # First acquisition creates a fully valid canonical row.
            inserted = conn.execute(text("""
                INSERT INTO geolink_scheduler_leases
                    (scheduler_name, owner_id, fencing_generation, lease_expires_at)
                VALUES (
                    :name, :owner, 1,
                    clock_timestamp() + (:duration * INTERVAL '1 second')
                )
                ON CONFLICT (scheduler_name) DO NOTHING
                RETURNING scheduler_name
            """), {"name": name, "owner": owner, "duration": duration}).first()
            row = conn.execute(text("""
                SELECT scheduler_name, owner_id, fencing_generation,
                       lease_expires_at, updated_at,
                       lease_expires_at <= clock_timestamp() AS expired
                FROM geolink_scheduler_leases
                WHERE scheduler_name=:name
                FOR UPDATE
            """), {"name": name}).mappings().one()

            # An unexpired lease is never reacquired, even by the same owner
            # string: two processes can share a hostname-based identity.
            if inserted is None and not row["expired"]:
                return None

            generation = (
                int(row["fencing_generation"])
                if inserted is not None
                else int(row["fencing_generation"]) + 1
            )

            updated = conn.execute(text("""
                UPDATE geolink_scheduler_leases
                SET owner_id=:owner,
                    fencing_generation=:generation,
                    lease_expires_at=clock_timestamp() + (:duration * INTERVAL '1 second'),
                    updated_at=clock_timestamp()
                WHERE scheduler_name=:name
                RETURNING scheduler_name, owner_id, fencing_generation,
                          lease_expires_at, updated_at
            """), {
                "name": name, "owner": owner,
                "generation": generation, "duration": duration,
            }).mappings().one()
            return self._decode(updated)

    def renew(
        self, scheduler_name: str, owner_id: str, fencing_generation: int,
        *, lease_seconds: float = 30.0,
    ) -> dict[str, Any] | None:
        name = self._identifier(scheduler_name, "scheduler_name")
        owner = self._identifier(owner_id, "owner_id")
        generation = self._generation(fencing_generation)
        duration = self._duration(lease_seconds)
        with self.engine.begin() as conn:
            row = conn.execute(text("""
                UPDATE geolink_scheduler_leases
                SET lease_expires_at=clock_timestamp() + (:duration * INTERVAL '1 second'),
                    updated_at=clock_timestamp()
                WHERE scheduler_name=:name AND owner_id=:owner
                  AND fencing_generation=:generation
                  AND lease_expires_at > clock_timestamp()
                RETURNING scheduler_name, owner_id, fencing_generation,
                          lease_expires_at, updated_at
            """), {
                "name": name, "owner": owner, "generation": generation,
                "duration": duration,
            }).mappings().first()
            return self._decode(row) if row is not None else None

    def is_current(
        self, scheduler_name: str, owner_id: str, fencing_generation: int
    ) -> bool:
        name = self._identifier(scheduler_name, "scheduler_name")
        owner = self._identifier(owner_id, "owner_id")
        generation = self._generation(fencing_generation)
        with self.engine.connect() as conn:
            result = conn.execute(text("""
                SELECT 1 FROM geolink_scheduler_leases
                WHERE scheduler_name=:name AND owner_id=:owner
                  AND fencing_generation=:generation
                  AND lease_expires_at > clock_timestamp()
            """), {
                "name": name, "owner": owner, "generation": generation,
            }).first()
        return result is not None

    def release(
        self, scheduler_name: str, owner_id: str, fencing_generation: int
    ) -> bool:
        name = self._identifier(scheduler_name, "scheduler_name")
        owner = self._identifier(owner_id, "owner_id")
        generation = self._generation(fencing_generation)
        with self.engine.begin() as conn:
            result = conn.execute(text("""
                UPDATE geolink_scheduler_leases
                SET lease_expires_at=clock_timestamp(), updated_at=clock_timestamp()
                WHERE scheduler_name=:name AND owner_id=:owner
                  AND fencing_generation=:generation
                  AND lease_expires_at > clock_timestamp()
            """), {
                "name": name, "owner": owner, "generation": generation,
            })
            if result.rowcount == 1:
                return True
            # Idempotent release: report success only when this exact owner and
            # fencing generation already released the lease. A successor's
            # generation can never be released by a stale owner.
            already_released = conn.execute(text("""
                SELECT 1 FROM geolink_scheduler_leases
                WHERE scheduler_name=:name AND owner_id=:owner
                  AND fencing_generation=:generation
                  AND lease_expires_at <= clock_timestamp()
            """), {
                "name": name, "owner": owner, "generation": generation,
            }).first()
            return already_released is not None

    def acquire_scheduler_lease(
        self, *, scheduler_name: str, owner_id: str, lease_seconds: float = 30.0,
    ) -> dict[str, Any] | None:
        """Compatibility API matching PostgreSQLInstitutionalStateStore."""
        return self.acquire(scheduler_name, owner_id, lease_seconds=lease_seconds)

    def renew_scheduler_lease(
        self, *, scheduler_name: str, owner_id: str, fencing_generation: int,
        lease_seconds: float = 30.0,
    ) -> bool:
        """Compatibility API matching PostgreSQLInstitutionalStateStore."""
        return self.renew(
            scheduler_name, owner_id, fencing_generation, lease_seconds=lease_seconds
        ) is not None

    def release_scheduler_lease(
        self, *, scheduler_name: str, owner_id: str, fencing_generation: int,
    ) -> bool:
        """Compatibility API matching PostgreSQLInstitutionalStateStore."""
        return self.release(scheduler_name, owner_id, fencing_generation)

    def close(self) -> None:
        if self._owns_engine:
            self.engine.dispose()
