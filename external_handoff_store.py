"""Durable, single-host lifecycle journal for external task handoffs.

Stores identifiers, state transitions, and a digest only. Task objectives, prompts,
credentials, provider payloads, and artifact contents are never persisted here.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from external_task_protocol import ExternalTaskEnvelope, validate_external_task

_STATES = {"received", "authorized", "dispatched", "running", "completed", "failed", "blocked", "cancelled"}
_TRANSITIONS = {
    "received": {"authorized", "blocked", "cancelled"},
    "authorized": {"dispatched", "blocked", "cancelled"},
    "dispatched": {"running", "completed", "failed", "blocked", "cancelled"},
    "running": {"completed", "failed", "blocked", "cancelled"},
}
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")
_DETAIL_FIELDS = {"decision_code", "provider_id", "tool_id", "reason_code", "attempt"}


class HandoffStoreError(RuntimeError):
    """Base error for durable handoff lifecycle operations."""


class HandoffConflict(HandoffStoreError):
    """Raised for idempotency collisions or invalid state transitions."""


class HandoffNotFound(HandoffStoreError):
    """Raised when a correlation ID is not present."""


class ExternalHandoffStore:
    """SQLite-backed append-only transition journal; single-host only."""

    def __init__(self, database_path: str = "data/geolink_handoffs.sqlite3") -> None:
        self.database_path = str(database_path)
        if self.database_path == ":memory:":
            raise ValueError("ExternalHandoffStore requires a file-backed database")
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS external_handoffs (
                    correlation_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    task_id TEXT NOT NULL,
                    project_id TEXT,
                    actor_id TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    request_digest TEXT NOT NULL,
                    state TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS external_handoff_events (
                    event_id TEXT PRIMARY KEY,
                    correlation_id TEXT NOT NULL REFERENCES external_handoffs(correlation_id),
                    actor_id TEXT NOT NULL,
                    from_state TEXT,
                    to_state TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    occurred_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_handoff_events_correlation
                    ON external_handoff_events(correlation_id, occurred_at);
                CREATE INDEX IF NOT EXISTS idx_handoffs_state
                    ON external_handoffs(state, updated_at);
            """)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.database_path, timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn

    @staticmethod
    def _details(value: Mapping[str, Any] | None) -> str:
        if value is None:
            value = {}
        if not isinstance(value, Mapping) or set(value) - _DETAIL_FIELDS:
            raise ValueError("event details contain unsupported fields")
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if key == "attempt":
                if not isinstance(item, int) or isinstance(item, bool) or item < 1:
                    raise ValueError("attempt must be a positive integer")
            else:
                if not isinstance(item, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", item):
                    raise ValueError(f"{key} must be a safe identifier")
            normalized[key] = item
        return json.dumps(normalized, separators=(",", ":"), sort_keys=True)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def receive(self, envelope: ExternalTaskEnvelope | Mapping[str, Any]) -> dict[str, Any]:
        """Persist receipt metadata; duplicate idempotency keys never create a second handoff."""
        parsed = validate_external_task(envelope)
        canonical = json.dumps(parsed.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        now = self._now()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT * FROM external_handoffs WHERE idempotency_key=?",
                    (parsed.idempotency_key,),
                ).fetchone()
                if existing is not None:
                    if existing["request_digest"] != digest:
                        raise HandoffConflict("idempotency key was reused with different request content")
                    conn.commit()
                    return dict(existing)
                collision = conn.execute(
                    "SELECT 1 FROM external_handoffs WHERE correlation_id=?",
                    (parsed.correlation_id,),
                ).fetchone()
                if collision is not None:
                    raise HandoffConflict("correlation_id is already in use")
                conn.execute("""
                    INSERT INTO external_handoffs
                    (correlation_id, idempotency_key, task_id, project_id, actor_id,
                     task_type, request_digest, state, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'received', ?, ?)
                """, (
                    parsed.correlation_id, parsed.idempotency_key,
                    parsed.request.task_id, parsed.request.project_id, parsed.actor_id,
                    parsed.request.task_type, digest, now, now,
                ))
                conn.execute("""
                    INSERT INTO external_handoff_events
                    (event_id, correlation_id, actor_id, from_state, to_state, details_json, occurred_at)
                    VALUES (?, ?, ?, NULL, 'received', '{}', ?)
                """, (str(uuid4()), parsed.correlation_id, parsed.actor_id, now))
                row = conn.execute(
                    "SELECT * FROM external_handoffs WHERE correlation_id=?",
                    (parsed.correlation_id,),
                ).fetchone()
                conn.commit()
                return dict(row)
            except Exception:
                conn.rollback()
                raise

    def transition(
        self, correlation_id: str, *, expected_state: str, to_state: str,
        actor_id: str, details: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Compare-and-swap a legal lifecycle transition and append its audit event."""
        for name, value in (("correlation_id", correlation_id), ("actor_id", actor_id)):
            if not isinstance(value, str) or not _ID.fullmatch(value):
                raise ValueError(f"{name} must be a valid identifier")
        if (not isinstance(expected_state, str) or expected_state not in _STATES
                or not isinstance(to_state, str) or to_state not in _STATES):
            raise ValueError("unsupported handoff state")
        if to_state not in _TRANSITIONS.get(expected_state, set()):
            raise HandoffConflict("requested handoff state transition is not allowed")
        details_json = self._details(details)
        now = self._now()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM external_handoffs WHERE correlation_id=?",
                    (correlation_id,),
                ).fetchone()
                if row is None:
                    raise HandoffNotFound("handoff correlation_id was not found")
                if row["state"] != expected_state:
                    raise HandoffConflict("handoff state changed; refresh before retrying")
                conn.execute("""
                    UPDATE external_handoffs SET state=?, updated_at=?
                    WHERE correlation_id=? AND state=?
                """, (to_state, now, correlation_id, expected_state))
                conn.execute("""
                    INSERT INTO external_handoff_events
                    (event_id, correlation_id, actor_id, from_state, to_state, details_json, occurred_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (str(uuid4()), correlation_id, actor_id, expected_state, to_state, details_json, now))
                updated = conn.execute(
                    "SELECT * FROM external_handoffs WHERE correlation_id=?",
                    (correlation_id,),
                ).fetchone()
                conn.commit()
                return dict(updated)
            except Exception:
                conn.rollback()
                raise

    def get(self, correlation_id: str) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM external_handoffs WHERE correlation_id=?",
                (correlation_id,),
            ).fetchone()
        if row is None:
            raise HandoffNotFound("handoff correlation_id was not found")
        return dict(row)

    def list_events(self, correlation_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            exists = conn.execute(
                "SELECT 1 FROM external_handoffs WHERE correlation_id=?",
                (correlation_id,),
            ).fetchone()
            if exists is None:
                raise HandoffNotFound("handoff correlation_id was not found")
            rows = conn.execute("""
                SELECT event_id, correlation_id, actor_id, from_state, to_state,
                       details_json, occurred_at
                FROM external_handoff_events WHERE correlation_id=?
                ORDER BY rowid ASC
            """, (correlation_id,)).fetchall()
        events = []
        for row in rows:
            event = dict(row)
            event["details"] = json.loads(event.pop("details_json"))
            events.append(event)
        return events
