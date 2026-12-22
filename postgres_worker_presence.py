"""Durable PostgreSQL worker presence with server-timed leases.

The runtime never creates or alters this schema. Apply the explicit migration before
opting a PostgreSQL worker into presence reporting.
"""
from __future__ import annotations

import json
import re
from typing import Iterable, Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

_INSTANCE_ID = re.compile(r"^[0-9a-fA-F-]{36}$")
_WORKER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")


class PostgreSQLWorkerPresenceStore:
    """Upsert process presence and expire it using PostgreSQL server time."""

    def __init__(self, database_url: str, *, engine: Engine | None = None) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
            raise ValueError("PostgreSQLWorkerPresenceStore requires a PostgreSQL URL")
        normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace(
            "postgresql://", "postgresql+psycopg://", 1
        )
        self.engine = engine or create_engine(normalized, pool_pre_ping=True, future=True, pool_timeout=5, connect_args={"connect_timeout": 5})
        self._owns_engine = engine is None

    @staticmethod
    def _validate_identity(
        instance_id: str,
        worker_id: str,
        hostname: str,
        role: str,
        model_provider: str,
        task_types: Iterable[str],
        capabilities: Iterable[str],
    ) -> tuple[str, str, str, str, str, str, str]:
        if not isinstance(instance_id, str) or not _INSTANCE_ID.fullmatch(instance_id):
            raise ValueError("instance_id must be a UUID string")
        if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
            raise ValueError("worker_id is invalid")
        for name, value, limit in (
            ("hostname", hostname, 255),
            ("role", role, 80),
            ("model_provider", model_provider, 64),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError(f"{name} must be a non-empty string of at most {limit} characters")
        def encode(items: Iterable[str], name: str) -> str:
            if isinstance(items, (str, bytes)):
                raise ValueError(f"{name} must be a collection of strings")
            values = tuple(sorted(set(items)))
            if any(not isinstance(item, str) or not item or len(item) > 120 for item in values):
                raise ValueError(f"{name} contains an invalid value")
            return json.dumps(values, separators=(",", ":"))
        return (
            instance_id, worker_id, hostname.strip(), role.strip(), model_provider.strip(),
            encode(task_types, "task_types"), encode(capabilities, "capabilities"),
        )

    def heartbeat(
        self,
        *,
        instance_id: str,
        worker_id: str,
        hostname: str,
        role: str,
        model_provider: str,
        task_types: Iterable[str],
        capabilities: Iterable[str],
        lease_seconds: int = 90,
    ) -> dict[str, float]:
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 15 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be an integer between 15 and 300")
        identity = self._validate_identity(
            instance_id, worker_id, hostname, role, model_provider, task_types, capabilities
        )
        with self.engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '5s'"))
            row = connection.execute(text("""
                INSERT INTO geolink_worker_presence
                    (instance_id,worker_id,hostname,role,model_provider,task_types_json,
                     capabilities_json,status,started_at,last_seen_at,lease_expires_at)
                VALUES
                    (:instance_id,:worker_id,:hostname,:role,:provider,:task_types,
                     :capabilities,'online',
                     EXTRACT(EPOCH FROM clock_timestamp()),
                     EXTRACT(EPOCH FROM clock_timestamp()),
                     EXTRACT(EPOCH FROM clock_timestamp()) + :lease_seconds)
                ON CONFLICT (instance_id) DO UPDATE SET
                    worker_id=EXCLUDED.worker_id,
                    hostname=EXCLUDED.hostname,
                    role=EXCLUDED.role,
                    model_provider=EXCLUDED.model_provider,
                    task_types_json=EXCLUDED.task_types_json,
                    capabilities_json=EXCLUDED.capabilities_json,
                    status='online',
                    last_seen_at=EXCLUDED.last_seen_at,
                    lease_expires_at=EXCLUDED.lease_expires_at
                RETURNING last_seen_at, lease_expires_at
            """), {
                "instance_id": identity[0],
                "worker_id": identity[1],
                "hostname": identity[2],
                "role": identity[3],
                "provider": identity[4],
                "task_types": identity[5],
                "capabilities": identity[6],
                "lease_seconds": lease_seconds,
            }).mappings().one()
        return {
            "last_seen_at": float(row["last_seen_at"]),
            "lease_expires_at": float(row["lease_expires_at"]),
        }

    def mark_offline(self, instance_id: str) -> bool:
        if not isinstance(instance_id, str) or not _INSTANCE_ID.fullmatch(instance_id):
            raise ValueError("instance_id must be a UUID string")
        with self.engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '5s'"))
            result = connection.execute(text("""
                UPDATE geolink_worker_presence
                SET status='offline',
                    last_seen_at=EXTRACT(EPOCH FROM clock_timestamp()),
                    lease_expires_at=EXTRACT(EPOCH FROM clock_timestamp())
                WHERE instance_id=:instance_id
            """), {"instance_id": instance_id})
        return result.rowcount == 1

    def close(self) -> None:
        if self._owns_engine:
            self.engine.dispose()
