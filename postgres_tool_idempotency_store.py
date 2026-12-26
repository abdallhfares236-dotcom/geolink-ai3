"""Migration-backed PostgreSQL idempotency reservations for external tool effects.

A running or failed reservation is never automatically reclaimed. A crashed
handler may already have caused an external side effect; only explicit operator
reconciliation can make a new outcome visible.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from typing import Any

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine


_SECRET = re.compile(r"(secret|token|password|api[_-]?key|authorization|cookie)", re.I)
_KEY = re.compile(r"^[a-f0-9]{64}$")
_TOOL = re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")
_VERSION = "20261226_tool_idempotency_v1"


def _canonical(value: Any) -> str:
    try:
        encoded = json.dumps(
            value, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":"),
        )
    except (TypeError, ValueError):
        raise ValueError("idempotency data must be finite JSON") from None
    if len(encoded.encode("utf-8")) > 256 * 1024:
        raise ValueError("idempotency data exceeds the storage limit")
    return encoded


def _redact(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return "[depth-limited]"
    if isinstance(value, Mapping):
        return {
            str(key): "[REDACTED]" if _SECRET.search(str(key)) else _redact(item, depth + 1)
            for key, item in list(value.items())[:100]
        }
    if isinstance(value, (list, tuple)):
        return [_redact(item, depth + 1) for item in value[:100]]
    if isinstance(value, str):
        return value[:4000]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return "[unsupported]"


class PostgreSQLToolIdempotencyStore:
    """Shared reservation/result store; runtime construction performs no DDL."""

    REQUIRED_TABLES = {"geolink_tool_execution_idempotency", "geolink_schema_migrations"}

    def __init__(self, database_url: str, *, engine: Engine | None = None):
        if engine is None:
            if not isinstance(database_url, str) or not database_url.startswith(
                ("postgresql://", "postgresql+psycopg://", "postgres://")
            ):
                raise ValueError("a PostgreSQL database URL is required")
            normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1)
            normalized = normalized.replace("postgresql://", "postgresql+psycopg://", 1)
            engine = create_engine(normalized, pool_pre_ping=True, future=True)
        self.engine = engine
        self._owns_engine = engine is not None and database_url is not None and not hasattr(engine, "_geolink_injected")
        try:
            tables = set(inspect(self.engine).get_table_names())
            missing = self.REQUIRED_TABLES - tables
            if missing:
                raise RuntimeError(
                    "tool idempotency schema is not provisioned; apply "
                    "migrations/20261226_tool_idempotency.sql before runtime startup"
                )
            with self.engine.connect() as connection:
                applied = connection.execute(text("""
                    SELECT 1 FROM geolink_schema_migrations WHERE version=:version
                """), {"version": _VERSION}).first()
            if applied is None:
                raise RuntimeError(
                    "tool idempotency migration version is not recorded; apply "
                    "migrations/20261226_tool_idempotency.sql before runtime startup"
                )
        except Exception:
            if self._owns_engine:
                self.engine.dispose()
            raise

    def close(self) -> None:
        if self._owns_engine:
            self.engine.dispose()

    @staticmethod
    def _digest(value: Any) -> str:
        return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()

    def reserve(
        self, *, key: str, tool_name: str, actor_id: str, actor_role: str,
        arguments: dict[str, Any], definition: Mapping[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise ValueError("invalid idempotency key")
        if not isinstance(tool_name, str) or not _TOOL.fullmatch(tool_name):
            raise ValueError("invalid tool name")
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 256:
            raise ValueError("a trusted actor_id is required")
        if not isinstance(actor_role, str) or not actor_role.strip() or len(actor_role) > 64:
            raise ValueError("invalid actor role")
        args_hash = self._digest(arguments)
        definition_hash = self._digest(definition)
        now = time.time()
        with self.engine.begin() as connection:
            inserted = connection.execute(text("""
                INSERT INTO geolink_tool_execution_idempotency
                    (idempotency_key,tool_name,actor_id,actor_role,arguments_hash,
                     definition_hash,status,result_json,created_at,updated_at)
                VALUES (:key,:tool,:actor,:role,:args_hash,:definition_hash,
                        'running',NULL,:now,:now)
                ON CONFLICT (idempotency_key) DO NOTHING
            """), {
                "key": key, "tool": tool_name, "actor": actor_id,
                "role": actor_role, "args_hash": args_hash,
                "definition_hash": definition_hash, "now": now,
            })
            if inserted.rowcount == 1:
                return {"status": "acquired"}
            suffix = " FOR UPDATE" if self.engine.dialect.name == "postgresql" else ""
            row = connection.execute(text("""
                SELECT tool_name,actor_id,actor_role,arguments_hash,definition_hash,
                       status,result_json
                FROM geolink_tool_execution_idempotency
                WHERE idempotency_key=:key
            """ + suffix), {"key": key}).mappings().first()
            if row is None:
                raise RuntimeError("idempotency reservation disappeared during lookup")
            if (
                row["tool_name"] != tool_name or row["actor_id"] != actor_id
                or row["actor_role"] != actor_role or row["arguments_hash"] != args_hash
                or row["definition_hash"] != definition_hash
            ):
                return {"status": "conflict"}
            if row["status"] == "completed":
                try:
                    result = json.loads(row["result_json"])
                except (TypeError, ValueError):
                    return {"status": "corrupt"}
                return {"status": "replay", "result": result}
            return {"status": row["status"]}

    def complete(self, key: str, result: dict[str, Any]) -> None:
        encoded = _canonical(_redact(result))
        with self.engine.begin() as connection:
            updated = connection.execute(text("""
                UPDATE geolink_tool_execution_idempotency
                SET status='completed',result_json=:result,updated_at=:now
                WHERE idempotency_key=:key AND status='running'
            """), {"result": encoded, "now": time.time(), "key": key})
            if updated.rowcount != 1:
                raise RuntimeError("durable idempotency reservation is not running")

    def fail(self, key: str, result: dict[str, Any]) -> None:
        encoded = _canonical(_redact(result))
        with self.engine.begin() as connection:
            connection.execute(text("""
                UPDATE geolink_tool_execution_idempotency
                SET status='failed',result_json=:result,updated_at=:now
                WHERE idempotency_key=:key AND status='running'
            """), {"result": encoded, "now": time.time(), "key": key})

    def release(self, key: str) -> None:
        """Release only before a handler side effect has begun."""
        with self.engine.begin() as connection:
            connection.execute(text("""
                DELETE FROM geolink_tool_execution_idempotency
                WHERE idempotency_key=:key AND status='running'
            """), {"key": key})

    def reconcile(self, key: str, *, result: dict[str, Any], outcome: str) -> None:
        """Explicit operator resolution; never called automatically by a worker."""
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise ValueError("invalid idempotency key")
        if outcome not in {"completed", "failed"}:
            raise ValueError("outcome must be completed or failed")
        encoded = _canonical(_redact(result))
        with self.engine.begin() as connection:
            updated = connection.execute(text("""
                UPDATE geolink_tool_execution_idempotency
                SET status=:status,result_json=:result,updated_at=:now
                WHERE idempotency_key=:key AND status IN ('running','failed')
            """), {
                "status": outcome, "result": encoded,
                "now": time.time(), "key": key,
            })
            if updated.rowcount != 1:
                raise RuntimeError("only a running or failed reservation can be reconciled")
