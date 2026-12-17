"""Database-clock scheduler leases with monotonically increasing fencing generations.

A lease generation is the fencing token: every new owner receives a larger value.
Consumers must carry that generation into protected writes and reject stale owners.
"""
from __future__ import annotations

import math
import re
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from task_queue import LeaseError

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")


class PostgreSQLSchedulerLeaseStore:
    """Shared scheduler ownership primitive for independent control-plane hosts."""

    def __init__(self, database_url: str, *, engine: Engine | None = None) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
            raise ValueError("PostgreSQLSchedulerLeaseStore requires a PostgreSQL URL")
        normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace(
            "postgresql://", "postgresql+psycopg://", 1
        )
        self.engine = engine or create_engine(normalized, pool_pre_ping=True, future=True)
        self._initialize()

    def _initialize(self) -> None:
        with self.engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_scheduler_leases (
                    scheduler_name VARCHAR(120) PRIMARY KEY,
                    owner_id VARCHAR(120),
                    fencing_generation BIGINT NOT NULL DEFAULT 0 CHECK(fencing_generation >= 0),
                    lease_until TIMESTAMPTZ,
                    heartbeat_at TIMESTAMPTZ,
                    CHECK ((owner_id IS NULL AND lease_until IS NULL) OR
                           (owner_id IS NOT NULL AND lease_until IS NOT NULL))
                )
            """))

    @staticmethod
    def _identifier(value: Any, name: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{name} must be a valid identifier")
        return value

    @staticmethod
    def _duration(value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ValueError("lease_seconds must be finite")
        return max(1.0, min(float(value), 3600.0))

    @staticmethod
    def _decode(row: Any) -> dict[str, Any]:
        return {
            "scheduler_name": row["scheduler_name"],
            "owner_id": row["owner_id"],
            "fencing_generation": int(row["fencing_generation"]),
            "lease_until": row["lease_until"],
            "heartbeat_at": row["heartbeat_at"],
        }

    def acquire(self, scheduler_name: str, owner_id: str, *, lease_seconds: float = 30.0) -> dict[str, Any] | None:
        name = self._identifier(scheduler_name, "scheduler_name")
        owner = self._identifier(owner_id, "owner_id")
        duration = self._duration(lease_seconds)
        with self.engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO geolink_scheduler_leases(scheduler_name)
                VALUES (:name) ON CONFLICT (scheduler_name) DO NOTHING
            """), {"name": name})
            row = conn.execute(text("""
                SELECT *, clock_timestamp() AS db_now
                FROM geolink_scheduler_leases
                WHERE scheduler_name=:name FOR UPDATE
            """), {"name": name}).mappings().one()
            current_owner = row["owner_id"]
            active = current_owner is not None and row["lease_until"] > row["db_now"]
            if active and current_owner != owner:
                return None
            generation = int(row["fencing_generation"])
            if not active:
                generation += 1
            updated = conn.execute(text("""
                UPDATE geolink_scheduler_leases
                SET owner_id=:owner, fencing_generation=:generation,
                    lease_until=clock_timestamp() + (:duration * INTERVAL '1 second'),
                    heartbeat_at=clock_timestamp()
                WHERE scheduler_name=:name
                RETURNING *, clock_timestamp() AS db_now
            """), {"name": name, "owner": owner, "generation": generation, "duration": duration}).mappings().one()
            return self._decode(updated)

    def renew(self, scheduler_name: str, owner_id: str, fencing_generation: int,
              *, lease_seconds: float = 30.0) -> dict[str, Any] | None:
        name = self._identifier(scheduler_name, "scheduler_name")
        owner = self._identifier(owner_id, "owner_id")
        duration = self._duration(lease_seconds)
        if isinstance(fencing_generation, bool) or not isinstance(fencing_generation, int) or fencing_generation < 1:
            raise ValueError("fencing_generation must be a positive integer")
        with self.engine.begin() as conn:
            row = conn.execute(text("""
                UPDATE geolink_scheduler_leases
                SET lease_until=clock_timestamp() + (:duration * INTERVAL '1 second'),
                    heartbeat_at=clock_timestamp()
                WHERE scheduler_name=:name AND owner_id=:owner
                  AND fencing_generation=:generation AND lease_until > clock_timestamp()
                RETURNING *, clock_timestamp() AS db_now
            """), {"name": name, "owner": owner, "generation": fencing_generation,
                   "duration": duration}).mappings().first()
            return self._decode(row) if row is not None else None

    def is_current(self, scheduler_name: str, owner_id: str, fencing_generation: int) -> bool:
        name = self._identifier(scheduler_name, "scheduler_name")
        owner = self._identifier(owner_id, "owner_id")
        if isinstance(fencing_generation, bool) or not isinstance(fencing_generation, int) or fencing_generation < 1:
            raise ValueError("fencing_generation must be a positive integer")
        with self.engine.connect() as conn:
            result = conn.execute(text("""
                SELECT 1 FROM geolink_scheduler_leases
                WHERE scheduler_name=:name AND owner_id=:owner
                  AND fencing_generation=:generation AND lease_until > clock_timestamp()
            """), {"name": name, "owner": owner, "generation": fencing_generation}).first()
        return result is not None

    def release(self, scheduler_name: str, owner_id: str, fencing_generation: int) -> bool:
        name = self._identifier(scheduler_name, "scheduler_name")
        owner = self._identifier(owner_id, "owner_id")
        if isinstance(fencing_generation, bool) or not isinstance(fencing_generation, int) or fencing_generation < 1:
            raise ValueError("fencing_generation must be a positive integer")
        with self.engine.begin() as conn:
            result = conn.execute(text("""
                UPDATE geolink_scheduler_leases
                SET owner_id=NULL, lease_until=NULL, heartbeat_at=clock_timestamp()
                WHERE scheduler_name=:name AND owner_id=:owner
                  AND fencing_generation=:generation
            """), {"name": name, "owner": owner, "generation": fencing_generation})
        return result.rowcount == 1

    def close(self) -> None:
        self.engine.dispose()
