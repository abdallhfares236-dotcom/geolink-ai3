"""PostgreSQL durable tool idempotency and redacted audit store.

A reserved key is never automatically reclaimed after an interrupted live handler:
the external side effect may already have happened. Such records fail closed as
'in_progress' until an operator reconciles them, avoiding duplicate side effects.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any, Mapping

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine


_SECRET = re.compile(r"(secret|token|password|api[_-]?key|authorization|cookie)", re.I)


def _redact(value: Any, depth: int = 0) -> Any:
    if depth > 5:
        return "[depth-limited]"
    if isinstance(value, Mapping):
        return {str(k): ("[REDACTED]" if _SECRET.search(str(k)) else _redact(v, depth + 1))
                for k, v in list(value.items())[:50]}
    if isinstance(value, (list, tuple)):
        return [_redact(v, depth + 1) for v in value[:50]]
    if isinstance(value, str):
        return value[:500]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return "[unsupported]"


class PostgreSQLToolExecutionStore:
    """Implements ToolExecutionEngine audit_store and durable idempotency_store APIs."""

    def __init__(self, database_url: str | None = None, *, engine: Engine | None = None):
        if engine is None:
            if not isinstance(database_url, str) or not database_url.startswith(
                ("postgresql://", "postgresql+psycopg://", "postgres://")
            ):
                raise ValueError("a PostgreSQL database URL is required")
            normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace(
                "postgresql://", "postgresql+psycopg://", 1
            )
            engine = create_engine(normalized, pool_pre_ping=True, future=True)
        self.engine = engine
        with self.engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_tool_execution_idempotency (
                    idempotency_key VARCHAR(64) PRIMARY KEY,
                    tool_name VARCHAR(64) NOT NULL,
                    arguments_hash VARCHAR(64) NOT NULL,
                    status VARCHAR(16) NOT NULL CHECK(status IN ('running','completed','failed')),
                    result_json TEXT,
                    created_at DOUBLE PRECISION NOT NULL,
                    updated_at DOUBLE PRECISION NOT NULL
                )
            """))
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_tool_audit_events (
                    event_id VARCHAR(36) PRIMARY KEY,
                    timestamp DOUBLE PRECISION NOT NULL,
                    actor_role VARCHAR(64) NOT NULL,
                    tool VARCHAR(64) NOT NULL,
                    status VARCHAR(64) NOT NULL,
                    details_json TEXT NOT NULL
                )
            """))
            conn.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_geolink_tool_audit_time
                ON geolink_tool_audit_events(timestamp)
            """))

    @staticmethod
    def _encoded(value: Any) -> str:
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                                 separators=(",", ":"))
        except (TypeError, ValueError):
            raise ValueError("value must be finite JSON data") from None
        if len(encoded.encode("utf-8")) > 256 * 1024:
            raise ValueError("value exceeds storage size limit")
        return encoded

    def reserve(self, key: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key):
            raise ValueError("invalid durable idempotency key")
        if not isinstance(tool_name, str) or not tool_name or len(tool_name) > 64:
            raise ValueError("invalid tool name")
        arguments_hash = hashlib.sha256(self._encoded(arguments).encode("utf-8")).hexdigest()
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            inserted = conn.execute(text("""
                INSERT INTO geolink_tool_execution_idempotency
                (idempotency_key,tool_name,arguments_hash,status,created_at,updated_at)
                VALUES (:key,:tool,:args_hash,'running',:now,:now)
                ON CONFLICT (idempotency_key) DO NOTHING RETURNING idempotency_key
            """), {"key": key, "tool": tool_name, "args_hash": arguments_hash, "now": now}).first()
            if inserted:
                return {"status": "acquired"}
            row = conn.execute(text("""
                SELECT tool_name,arguments_hash,status,result_json
                FROM geolink_tool_execution_idempotency
                WHERE idempotency_key=:key FOR UPDATE
            """), {"key": key}).mappings().one()
            if row["tool_name"] != tool_name or row["arguments_hash"] != arguments_hash:
                return {"status": "conflict"}
            if row["status"] == "completed":
                return {"status": "replay", "result": json.loads(row["result_json"])}
            return {"status": row["status"]}

    def complete(self, key: str, result: dict[str, Any]) -> None:
        encoded = self._encoded(result)
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            updated = conn.execute(text("""
                UPDATE geolink_tool_execution_idempotency
                SET status='completed', result_json=:result, updated_at=:now
                WHERE idempotency_key=:key AND status='running'
            """), {"result": encoded, "now": now, "key": key})
            if updated.rowcount != 1:
                raise RuntimeError("durable idempotency reservation was lost")

    def fail(self, key: str, result: dict[str, Any]) -> None:
        encoded = self._encoded(result)
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            conn.execute(text("""
                UPDATE geolink_tool_execution_idempotency
                SET status='failed', result_json=:result, updated_at=:now
                WHERE idempotency_key=:key AND status='running'
            """), {"result": encoded, "now": now, "key": key})

    def release(self, key: str) -> None:
        """Release only before any side effect (e.g. approval or audit precondition failed)."""
        with self.engine.begin() as conn:
            conn.execute(text("""
                DELETE FROM geolink_tool_execution_idempotency
                WHERE idempotency_key=:key AND status='running'
            """), {"key": key})

    def reconcile(self, key: str, *, result: dict[str, Any], outcome: str) -> None:
        """Explicit operator action to resolve a crashed in-flight reservation."""
        if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key):
            raise ValueError("invalid durable idempotency key")
        if outcome not in {"completed", "failed"}:
            raise ValueError("outcome must be completed or failed")
        encoded = self._encoded(result)
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            updated = conn.execute(text("""
                UPDATE geolink_tool_execution_idempotency
                SET status=:status, result_json=:result, updated_at=:now
                WHERE idempotency_key=:key AND status='running'
            """), {"status": outcome, "result": encoded, "now": now, "key": key})
            if updated.rowcount != 1:
                raise RuntimeError("only an in-flight reservation can be reconciled")

    def record(self, event: Mapping[str, Any]) -> str:
        if not isinstance(event, Mapping):
            raise TypeError("event must be a mapping")
        timestamp, actor, tool, status = (event.get(k) for k in ("timestamp", "actor_role", "tool", "status"))
        if (not isinstance(timestamp, (int, float)) or isinstance(timestamp, bool)
                or not math.isfinite(float(timestamp))):
            raise ValueError("invalid event timestamp")
        if not isinstance(actor, str) or not actor or len(actor) > 64:
            raise ValueError("invalid actor role")
        if not isinstance(tool, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{1,63}", tool):
            raise ValueError("invalid tool name")
        if not isinstance(status, str) or not status or len(status) > 64:
            raise ValueError("invalid event status")
        details = _redact(event.get("details", {}))
        encoded = self._encoded(details)
        import uuid
        event_id = str(uuid.uuid4())
        with self.engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO geolink_tool_audit_events
                (event_id,timestamp,actor_role,tool,status,details_json)
                VALUES (:id,:ts,:actor,:tool,:status,:details)
            """), {"id": event_id, "ts": float(timestamp), "actor": actor,
                   "tool": tool, "status": status, "details": encoded})
        return event_id

    def list_events(self, limit: int = 50) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        with self.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT timestamp,actor_role,tool,status,details_json
                FROM geolink_tool_audit_events ORDER BY timestamp DESC LIMIT :limit
            """), {"limit": max(1, min(limit, 500))}).mappings().all()
        return [{"timestamp": row["timestamp"], "actor_role": row["actor_role"],
                 "tool": row["tool"], "status": row["status"],
                 "details": json.loads(row["details_json"])} for row in rows]

    def create_tool_execution_engine(self, registry: Any, *, mode: str = "live",
                                     approval_store: Any | None = None, **kwargs: Any):
        """Build a ToolExecutionEngine wired to this same durable audit/idempotency store."""
        from tool_runtime import ToolExecutionEngine
        return ToolExecutionEngine(
            registry, mode=mode, audit_store=self, idempotency_store=self,
            approval_store=approval_store, **kwargs,
        )

    def close(self) -> None:
        self.engine.dispose()
