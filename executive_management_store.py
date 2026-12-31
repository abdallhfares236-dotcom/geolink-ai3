"""Durable PostgreSQL records for executive cycles and workforce proposals."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine


class ExecutiveManagementStore:
    """Idempotent executive decision log; stores proposals, never activates workers."""

    def __init__(self, engine: Engine, *, initialize_schema: bool = False) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("engine must be a SQLAlchemy Engine")
        if not isinstance(initialize_schema, bool):
            raise TypeError("initialize_schema must be boolean")
        self.engine = engine
        if initialize_schema:
            self.create_schema()

    def create_schema(self) -> None:
        """Explicitly create the test schema; production uses the reviewed SQL migration."""
        with self.engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_executive_cycles (
                    cycle_id VARCHAR(160) PRIMARY KEY,
                    content_hash VARCHAR(64) NOT NULL,
                    cycle_json TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL
                )
            """))
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_workforce_proposals (
                    proposal_id VARCHAR(160) PRIMARY KEY,
                    content_hash VARCHAR(64) NOT NULL,
                    proposal_json TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL
                )
            """))
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_executive_dispatches (
                    cycle_id VARCHAR(160) PRIMARY KEY
                        REFERENCES geolink_executive_cycles(cycle_id) ON DELETE RESTRICT,
                    content_hash VARCHAR(64) NOT NULL,
                    dispatch_json TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL
                )
            """))
            connection.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_geolink_executive_cycles_created
                ON geolink_executive_cycles(created_at DESC)
            """))

    @staticmethod
    def _canonical(record: dict[str, Any]) -> tuple[str, str]:
        if not isinstance(record, dict) or not record:
            raise ValueError("record must be a non-empty JSON object")
        try:
            encoded = json.dumps(
                record, ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("record must contain finite JSON-compatible values") from exc
        return encoded, sha256(encoded.encode("utf-8")).hexdigest()

    def _record(self, table: str, key_name: str, payload_name: str,
                record_id: str, record: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(record_id, str) or not record_id.strip() or len(record_id) > 160:
            raise ValueError("record_id must contain 1-160 characters")
        encoded, digest = self._canonical(record)
        # Table/column names are selected only by internal callers, never user input.
        with self.engine.begin() as connection:
            connection.execute(text(f"""
                INSERT INTO {table} ({key_name}, content_hash, {payload_name}, created_at)
                VALUES (:record_id, :digest, :encoded, :created_at)
                ON CONFLICT ({key_name}) DO NOTHING
            """), {
                "record_id": record_id, "digest": digest, "encoded": encoded,
                "created_at": datetime.now(timezone.utc),
            })
            existing = connection.execute(text(f"""
                SELECT content_hash FROM {table} WHERE {key_name} = :record_id
            """), {"record_id": record_id}).scalar_one()
        if existing != digest:
            raise ValueError("record_id already exists with different content")
        return {"record_id": record_id, "content_hash": digest, "stored": True}

    def record_cycle(self, cycle_id: str, cycle: dict[str, Any]) -> dict[str, Any]:
        return self._record(
            "geolink_executive_cycles", "cycle_id", "cycle_json", cycle_id, cycle
        )

    def get_cycle(self, cycle_id: str) -> dict[str, Any] | None:
        """Fetch one exact executive cycle so crash recovery can avoid regenerating it."""
        if not isinstance(cycle_id, str) or not cycle_id.strip() or len(cycle_id) > 160:
            raise ValueError("cycle_id must contain 1-160 characters")
        with self.engine.connect() as connection:
            row = connection.execute(text("""
                SELECT cycle_id, cycle_json, created_at
                FROM geolink_executive_cycles
                WHERE cycle_id=:cycle_id
            """), {"cycle_id": cycle_id}).mappings().first()
        if row is None:
            return None
        return {
            "cycle_id": row["cycle_id"],
            "cycle": json.loads(row["cycle_json"]),
            "created_at": row["created_at"].isoformat()
            if hasattr(row["created_at"], "isoformat") else str(row["created_at"]),
        }

    def record_dispatch(self, cycle_id: str, dispatch: dict[str, Any]) -> dict[str, Any]:
        """Persist immutable evidence linking one executive cycle to its durable planner goal."""
        return self._record(
            "geolink_executive_dispatches", "cycle_id", "dispatch_json",
            cycle_id, dispatch,
        )

    def get_dispatch(self, cycle_id: str) -> dict[str, Any] | None:
        """Read the exact durable dispatch receipt for one executive cycle."""
        if not isinstance(cycle_id, str) or not cycle_id.strip() or len(cycle_id) > 160:
            raise ValueError("cycle_id must contain 1-160 characters")
        with self.engine.connect() as connection:
            row = connection.execute(text("""
                SELECT cycle_id, dispatch_json, created_at
                FROM geolink_executive_dispatches
                WHERE cycle_id=:cycle_id
            """), {"cycle_id": cycle_id}).mappings().first()
        if row is None:
            return None
        return {
            "cycle_id": row["cycle_id"],
            "dispatch": json.loads(row["dispatch_json"]),
            "created_at": row["created_at"].isoformat()
            if hasattr(row["created_at"], "isoformat") else str(row["created_at"]),
        }

    def record_workforce_proposal(self, proposal_id: str, proposal: dict[str, Any]) -> dict[str, Any]:
        return self._record(
            "geolink_workforce_proposals", "proposal_id", "proposal_json",
            proposal_id, proposal,
        )

    def record_skill_proposal(self, proposal_id: str, proposal: dict[str, Any]) -> dict[str, Any]:
        """Persist an evidence-gated skill evolution proposal without activating it."""
        return self._record(
            "geolink_workforce_proposals", "proposal_id", "proposal_json",
            proposal_id, proposal,
        )

    def list_cycles(self, limit: int = 50) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        with self.engine.connect() as connection:
            rows = connection.execute(text("""
                SELECT cycle_id, cycle_json, created_at
                FROM geolink_executive_cycles
                ORDER BY created_at DESC LIMIT :limit
            """), {"limit": limit}).mappings().all()
        return [{
            "cycle_id": row["cycle_id"], "cycle": json.loads(row["cycle_json"]),
            "created_at": row["created_at"].isoformat()
            if hasattr(row["created_at"], "isoformat") else str(row["created_at"]),
        } for row in rows]


    def get_workforce_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        """Fetch one exact proposal by primary key without relying on a bounded inbox page."""
        if not isinstance(proposal_id, str) or not proposal_id.strip() or len(proposal_id) > 160:
            raise ValueError("proposal_id must contain 1-160 characters")
        with self.engine.connect() as connection:
            row = connection.execute(text("""
                SELECT proposal_id, proposal_json, created_at
                FROM geolink_workforce_proposals
                WHERE proposal_id=:proposal_id
            """), {"proposal_id": proposal_id}).mappings().first()
        if row is None:
            return None
        return {
            "proposal_id": row["proposal_id"],
            "proposal": json.loads(row["proposal_json"]),
            "created_at": row["created_at"].isoformat()
            if hasattr(row["created_at"], "isoformat") else str(row["created_at"]),
        }

    def list_workforce_proposals(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return a bounded, newest-first review inbox without mutating proposal state.

        Proposal status remains part of the immutable JSON decision record; callers
        can filter the returned bounded page without silently rewriting history.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        with self.engine.connect() as connection:
            rows = connection.execute(text("""
                SELECT proposal_id, proposal_json, created_at
                FROM geolink_workforce_proposals
                ORDER BY created_at DESC, proposal_id ASC
                LIMIT :limit
            """), {"limit": limit}).mappings().all()
        return [{
            "proposal_id": row["proposal_id"],
            "proposal": json.loads(row["proposal_json"]),
            "created_at": row["created_at"].isoformat()
            if hasattr(row["created_at"], "isoformat") else str(row["created_at"]),
        } for row in rows]
