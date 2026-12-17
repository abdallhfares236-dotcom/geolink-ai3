"""Durable, redacted SQLite audit events for GeoLink tool execution."""
from __future__ import annotations

from contextlib import contextmanager
import json
import math
import re
import sqlite3
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4


_SECRET_KEY = re.compile(r"(secret|token|password|api[_-]?key|authorization|cookie)", re.I)
_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")
_MAX_DETAILS_BYTES = 16 * 1024


def _redact(value: Any, depth: int = 0) -> Any:
    if depth > 5:
        return "[depth-limited]"
    if isinstance(value, Mapping):
        return {
            str(key): ("[REDACTED]" if _SECRET_KEY.search(str(key)) else _redact(item, depth + 1))
            for key, item in list(value.items())[:50]
        }
    if isinstance(value, (list, tuple)):
        return [_redact(item, depth + 1) for item in value[:50]]
    if isinstance(value, str):
        return value[:500]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return "[unsupported]"


class ToolAuditStore:
    """Append-only SQLite event store; it never records raw tool arguments."""

    def __init__(self, database_path: str = "data/geolink_tool_audit.sqlite3") -> None:
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty string")
        if database_path == ":memory:":
            raise ValueError("ToolAuditStore requires a durable file path")
        self.database_path = database_path
        Path(database_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS geolink_tool_audit_events (
                    event_id TEXT PRIMARY KEY,
                    timestamp REAL NOT NULL,
                    actor_role TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    status TEXT NOT NULL,
                    details_json TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_tool_audit_timestamp
                ON geolink_tool_audit_events(timestamp)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_tool_audit_tool
                ON geolink_tool_audit_events(tool, timestamp)
            """)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.database_path, timeout=10.0)

    @contextmanager
    def _connection(self):
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def record(self, event: Mapping[str, Any]) -> str:
        if not isinstance(event, Mapping):
            raise TypeError("event must be a mapping")
        timestamp = event.get("timestamp")
        actor_role = event.get("actor_role")
        tool = event.get("tool")
        status = event.get("status")
        details = event.get("details", {})
        if (isinstance(timestamp, bool) or not isinstance(timestamp, (int, float))
                or not math.isfinite(float(timestamp))):
            raise ValueError("event timestamp must be finite")
        if not isinstance(actor_role, str) or not actor_role or len(actor_role) > 64:
            raise ValueError("event actor_role is invalid")
        if not isinstance(tool, str) or not _TOOL_NAME.fullmatch(tool):
            raise ValueError("event tool name is invalid")
        if not isinstance(status, str) or not status or len(status) > 64:
            raise ValueError("event status is invalid")
        if not isinstance(details, Mapping):
            raise ValueError("event details must be a mapping")
        # Validate and bound the caller's complete payload BEFORE redaction or
        # truncation. Otherwise a huge value could be silently shortened and
        # bypass the storage contract.
        try:
            raw_encoded = json.dumps(details, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            raise ValueError("event details must be finite JSON data") from None
        if len(raw_encoded.encode("utf-8")) > _MAX_DETAILS_BYTES:
            raise ValueError("event details exceed the storage limit")

        clean_details = _redact(details)
        try:
            encoded = json.dumps(clean_details, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            raise ValueError("event details must be finite JSON data") from None
        if len(encoded.encode("utf-8")) > _MAX_DETAILS_BYTES:
            raise ValueError("event details exceed the storage limit")
        event_id = str(uuid4())
        with self._connection() as conn:
            conn.execute(
                """INSERT INTO geolink_tool_audit_events
                   (event_id, timestamp, actor_role, tool, status, details_json)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (event_id, float(timestamp), actor_role, tool, status, encoded),
            )
        return event_id

    def list_events(self, limit: int = 50) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        safe_limit = max(1, min(limit, 500))
        with self._connection() as conn:
            rows = conn.execute(
                """SELECT timestamp, actor_role, tool, status, details_json
                   FROM geolink_tool_audit_events
                   ORDER BY rowid DESC LIMIT ?""",
                (safe_limit,),
            ).fetchall()
        return [
            {
                "timestamp": row[0],
                "actor_role": row[1],
                "tool": row[2],
                "status": row[3],
                "details": json.loads(row[4]),
            }
            for row in rows
        ]
