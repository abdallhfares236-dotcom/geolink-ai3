"""Durable PostgreSQL worker-process presence and logical specialist inventory.

Rows distinguish a registered specialist handler from the runtime process that
hosts it. They are operational telemetry, not proof of independent processes.
"""
from __future__ import annotations

import json
import time
from typing import Any, Iterable, Mapping

from sqlalchemy import Engine, text


class WorkerPresenceStore:
    """Persist worker registry snapshots and process liveness in the shared database."""

    def __init__(self, engine: Engine) -> None:
        if engine is None or not callable(getattr(engine, "begin", None)):
            raise TypeError("a SQLAlchemy engine is required")
        self.engine = engine
        with self.engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_worker_presence (
                    worker_id VARCHAR(120) PRIMARY KEY,
                    runtime_worker_id VARCHAR(120) NOT NULL,
                    name VARCHAR(120) NOT NULL,
                    role VARCHAR(40) NOT NULL,
                    model_provider VARCHAR(80) NOT NULL,
                    task_types_json TEXT NOT NULL,
                    capabilities_json TEXT NOT NULL,
                    runtime_status VARCHAR(20) NOT NULL,
                    last_seen_at DOUBLE PRECISION NOT NULL,
                    stats_json TEXT NOT NULL
                )
            """))
            connection.execute(text(
                "CREATE INDEX IF NOT EXISTS idx_geolink_worker_presence_seen "
                "ON geolink_worker_presence(last_seen_at)"
            ))

    def record_snapshot(
        self,
        workers: Iterable[Mapping[str, Any]],
        *,
        runtime_worker_id: str,
        runtime_status: str,
        stats: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> int:
        """Upsert the registry inventory for one runtime heartbeat."""
        if not isinstance(runtime_worker_id, str) or not runtime_worker_id.strip():
            raise ValueError("runtime_worker_id is required")
        if runtime_status not in {"starting", "running", "stopping", "stopped"}:
            raise ValueError("invalid runtime_status")
        if stats is not None and not isinstance(stats, Mapping):
            raise TypeError("stats must be a mapping")
        timestamp = time.time() if now is None else float(now)
        if timestamp <= 0:
            raise ValueError("now must be a positive timestamp")
        safe_stats = dict(stats or {})
        # Only scalar operational counters are persisted; arbitrary task payloads
        # and provider response bodies must never enter the presence table.
        safe_stats = {
            str(key): value for key, value in safe_stats.items()
            if isinstance(key, str) and isinstance(value, (str, int, float, bool, type(None)))
        }
        encoded_stats = json.dumps(safe_stats, sort_keys=True, separators=(",", ":"))
        rows = []
        seen: set[str] = set()
        for worker in workers:
            if not isinstance(worker, Mapping):
                raise TypeError("worker entries must be mappings")
            worker_id = worker.get("worker_id")
            if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 120:
                raise ValueError("worker_id must contain 1-120 characters")
            if worker_id in seen:
                raise ValueError("duplicate worker_id in presence snapshot")
            seen.add(worker_id)
            name = worker.get("name", worker_id)
            role = worker.get("role", "general")
            provider = worker.get("model_provider", "unknown")
            task_types = worker.get("task_types", [])
            capabilities = worker.get("capabilities", [])
            if not all(isinstance(value, str) and value.strip() for value in (name, role, provider)):
                raise ValueError("worker name, role and model provider must be non-empty strings")
            if not isinstance(task_types, (list, tuple)) or any(not isinstance(v, str) for v in task_types):
                raise ValueError("task_types must be a string list")
            if not isinstance(capabilities, (list, tuple)) or any(not isinstance(v, str) for v in capabilities):
                raise ValueError("capabilities must be a string list")
            rows.append({
                "worker_id": worker_id,
                "runtime_worker_id": runtime_worker_id,
                "name": name[:120],
                "role": role[:40],
                "model_provider": provider[:80],
                "task_types_json": json.dumps(list(task_types), separators=(",", ":")),
                "capabilities_json": json.dumps(list(capabilities), separators=(",", ":")),
                "runtime_status": runtime_status,
                "last_seen_at": timestamp,
                "stats_json": encoded_stats,
            })
        if not rows:
            return 0
        statement = text("""
            INSERT INTO geolink_worker_presence (
                worker_id, runtime_worker_id, name, role, model_provider,
                task_types_json, capabilities_json, runtime_status, last_seen_at, stats_json
            ) VALUES (
                :worker_id, :runtime_worker_id, :name, :role, :model_provider,
                :task_types_json, :capabilities_json, :runtime_status, :last_seen_at, :stats_json
            )
            ON CONFLICT(worker_id) DO UPDATE SET
                runtime_worker_id=excluded.runtime_worker_id,
                name=excluded.name,
                role=excluded.role,
                model_provider=excluded.model_provider,
                task_types_json=excluded.task_types_json,
                capabilities_json=excluded.capabilities_json,
                runtime_status=excluded.runtime_status,
                last_seen_at=excluded.last_seen_at,
                stats_json=excluded.stats_json
        """)
        with self.engine.begin() as connection:
            connection.execute(statement, rows)
        return len(rows)

    def list_workers(self, *, stale_after_seconds: float = 45.0,
                     now: float | None = None) -> list[dict[str, Any]]:
        if isinstance(stale_after_seconds, bool) or stale_after_seconds <= 0:
            raise ValueError("stale_after_seconds must be positive")
        timestamp = time.time() if now is None else float(now)
        with self.engine.connect() as connection:
            rows = connection.execute(text("""
                SELECT worker_id, runtime_worker_id, name, role, model_provider,
                       task_types_json, capabilities_json, runtime_status,
                       last_seen_at, stats_json
                FROM geolink_worker_presence
                ORDER BY role, worker_id
            """)).mappings().all()
        result = []
        for row in rows:
            last_seen = float(row["last_seen_at"])
            result.append({
                "worker_id": row["worker_id"],
                "runtime_worker_id": row["runtime_worker_id"],
                "name": row["name"],
                "role": row["role"],
                "model_provider": row["model_provider"],
                "task_types": json.loads(row["task_types_json"]),
                "capabilities": json.loads(row["capabilities_json"]),
                "runtime_status": row["runtime_status"],
                "last_seen_at": last_seen,
                "stale": timestamp - last_seen > stale_after_seconds,
                "stats": json.loads(row["stats_json"]),
            })
        return result
