"""Shared PostgreSQL append-only audit events for governed tool execution."""
from __future__ import annotations

import json
from typing import Any, Mapping
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from tool_audit_store import _MAX_DETAILS_BYTES, _TOOL_NAME, _redact


class PostgreSQLToolAuditStore:
    """PostgreSQL implementation of the ToolAuditStore record/list contract."""

    def __init__(self, database_url: str, *, engine: Engine | None = None, initialize_schema: bool = False) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("PostgreSQL audit database URL is required")
        if not database_url.startswith((
            "postgresql://", "postgresql+psycopg://", "postgres://"
        )):
            raise ValueError("PostgreSQLToolAuditStore requires a PostgreSQL URL")
        normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1)
        normalized = normalized.replace("postgresql://", "postgresql+psycopg://", 1)
        self.engine = engine or create_engine(normalized, pool_pre_ping=True, future=True)
        self._owns_engine = engine is None
        if initialize_schema:
            self.initialize_schema(self.engine)

    @staticmethod
    def initialize_schema(engine: Engine) -> None:
        """Provision the audit table and immutability triggers during migration/setup."""
        with engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_tool_audit_events (
                    event_id VARCHAR(36) PRIMARY KEY,
                    timestamp DOUBLE PRECISION NOT NULL,
                    actor_role VARCHAR(64) NOT NULL,
                    tool VARCHAR(64) NOT NULL,
                    status VARCHAR(64) NOT NULL,
                    details_json TEXT NOT NULL
                )
            """))
            connection.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_tool_audit_timestamp
                ON geolink_tool_audit_events(timestamp)
            """))
            connection.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_tool_audit_tool
                ON geolink_tool_audit_events(tool, timestamp)
            """))
            if engine.dialect.name == "postgresql":
                connection.execute(text("""
                    CREATE OR REPLACE FUNCTION geolink_reject_tool_audit_mutation()
                    RETURNS trigger LANGUAGE plpgsql AS $geolink$
                    BEGIN
                        RAISE EXCEPTION 'tool audit events are append-only';
                    END;
                    $geolink$
                """))
                connection.execute(text("""
                    DROP TRIGGER IF EXISTS trg_geolink_tool_audit_immutable
                    ON geolink_tool_audit_events
                """))
                connection.execute(text("""
                    CREATE TRIGGER trg_geolink_tool_audit_immutable
                    BEFORE UPDATE OR DELETE ON geolink_tool_audit_events
                    FOR EACH ROW EXECUTE FUNCTION geolink_reject_tool_audit_mutation()
                """))
                connection.execute(text("""
                    DROP TRIGGER IF EXISTS trg_geolink_tool_audit_no_truncate
                    ON geolink_tool_audit_events
                """))
                connection.execute(text("""
                    CREATE TRIGGER trg_geolink_tool_audit_no_truncate
                    BEFORE TRUNCATE ON geolink_tool_audit_events
                    FOR EACH STATEMENT EXECUTE FUNCTION geolink_reject_tool_audit_mutation()
                """))

    def record(self, event: Mapping[str, Any]) -> str:
        if not isinstance(event, Mapping):
            raise TypeError("event must be a mapping")
        timestamp = event.get("timestamp")
        actor_role = event.get("actor_role")
        tool = event.get("tool")
        status = event.get("status")
        details = event.get("details", {})
        if (isinstance(timestamp, bool) or not isinstance(timestamp, (int, float))
                or not __import__("math").isfinite(float(timestamp))):
            raise ValueError("event timestamp must be finite")
        if not isinstance(actor_role, str) or not actor_role or len(actor_role) > 64:
            raise ValueError("event actor_role is invalid")
        if not isinstance(tool, str) or not _TOOL_NAME.fullmatch(tool):
            raise ValueError("event tool name is invalid")
        if not isinstance(status, str) or not status or len(status) > 64:
            raise ValueError("event status is invalid")
        if not isinstance(details, Mapping):
            raise ValueError("event details must be a mapping")
        try:
            raw_encoded = json.dumps(details, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            raise ValueError("event details must be finite JSON data") from None
        if len(raw_encoded.encode("utf-8")) > _MAX_DETAILS_BYTES:
            raise ValueError("event details exceed the storage limit")
        clean_details = _redact(details)
        encoded = json.dumps(clean_details, ensure_ascii=False, allow_nan=False)
        if len(encoded.encode("utf-8")) > _MAX_DETAILS_BYTES:
            raise ValueError("event details exceed the storage limit")

        event_id = str(uuid4())
        with self.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO geolink_tool_audit_events
                    (event_id, timestamp, actor_role, tool, status, details_json)
                VALUES (:event_id, :timestamp, :actor_role, :tool, :status, :details_json)
            """), {
                "event_id": event_id,
                "timestamp": float(timestamp),
                "actor_role": actor_role,
                "tool": tool,
                "status": status,
                "details_json": encoded,
            })
        return event_id

    def list_events(self, limit: int = 50) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        safe_limit = max(1, min(limit, 500))
        with self.engine.begin() as connection:
            rows = connection.execute(text("""
                SELECT timestamp, actor_role, tool, status, details_json
                FROM geolink_tool_audit_events
                ORDER BY timestamp DESC, event_id DESC
                LIMIT :limit
            """), {"limit": safe_limit}).mappings().all()
        return [{
            "timestamp": row["timestamp"],
            "actor_role": row["actor_role"],
            "tool": row["tool"],
            "status": row["status"],
            "details": json.loads(row["details_json"]),
        } for row in rows]

    def close(self) -> None:
        """Dispose only an engine created and owned by this store."""
        if self._owns_engine:
            self.engine.dispose()
