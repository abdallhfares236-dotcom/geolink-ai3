"""Append-only, idempotent persistence for institutional training cycles.

Runtime construction is read-only: production schema is provisioned only by the
operator-applied PostgreSQL migration. This ledger is intentionally separate from
executive decisions and skill-effectiveness measurements.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine


class InstitutionalLearningLedger:
    """Persist immutable training reports with content-addressed replay protection."""

    TABLE = "geolink_institutional_learning_cycles"

    def __init__(self, engine: Engine, *, initialize_schema: bool = False) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("engine must be a SQLAlchemy Engine")
        if not isinstance(initialize_schema, bool):
            raise TypeError("initialize_schema must be boolean")
        self.engine = engine
        if initialize_schema:
            self.create_schema()

    def create_schema(self) -> None:
        """Create an isolated test schema; production uses the explicit SQL migration."""
        with self.engine.begin() as connection:
            connection.execute(text(f"""
                CREATE TABLE IF NOT EXISTS {self.TABLE} (
                    cycle_id VARCHAR(160) PRIMARY KEY,
                    content_hash VARCHAR(64) NOT NULL,
                    report_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """))
            connection.execute(text(f"""
                CREATE INDEX IF NOT EXISTS idx_geolink_learning_cycles_created
                ON {self.TABLE}(created_at DESC, cycle_id ASC)
            """))

    @staticmethod
    def _canonical(report: dict[str, Any]) -> tuple[str, str]:
        if not isinstance(report, dict) or not report:
            raise ValueError("report must be a non-empty JSON object")
        try:
            encoded = json.dumps(
                report, ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("report must contain finite JSON-compatible values") from exc
        return encoded, sha256(encoded.encode("utf-8")).hexdigest()

    @staticmethod
    def _validate_cycle_id(cycle_id: str) -> str:
        if (not isinstance(cycle_id, str) or not cycle_id.strip()
                or len(cycle_id) > 160 or cycle_id != cycle_id.strip()):
            raise ValueError("cycle_id must contain 1-160 non-padded characters")
        return cycle_id

    def record_cycle(self, cycle_id: str, report: dict[str, Any]) -> dict[str, Any]:
        """Insert once; identical retries are safe and conflicting replays fail closed."""
        cycle_id = self._validate_cycle_id(cycle_id)
        encoded, digest = self._canonical(report)
        with self.engine.begin() as connection:
            connection.execute(text(f"""
                INSERT INTO {self.TABLE}
                    (cycle_id, content_hash, report_json, created_at)
                VALUES (:cycle_id, :digest, :report, :created_at)
                ON CONFLICT (cycle_id) DO NOTHING
            """), {
                "cycle_id": cycle_id,
                "digest": digest,
                "report": encoded,
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
            existing = connection.execute(text(f"""
                SELECT content_hash FROM {self.TABLE} WHERE cycle_id=:cycle_id
            """), {"cycle_id": cycle_id}).scalar_one()
        if existing != digest:
            raise ValueError("cycle_id already exists with different content")
        return {"cycle_id": cycle_id, "content_hash": digest, "stored": True}

    def get_cycle(self, cycle_id: str) -> dict[str, Any] | None:
        """Read an exact cycle and verify its stored digest before returning it."""
        cycle_id = self._validate_cycle_id(cycle_id)
        with self.engine.connect() as connection:
            row = connection.execute(text(f"""
                SELECT cycle_id, content_hash, report_json, created_at
                FROM {self.TABLE} WHERE cycle_id=:cycle_id
            """), {"cycle_id": cycle_id}).mappings().first()
        if row is None:
            return None
        try:
            report = json.loads(row["report_json"])
            _, digest = self._canonical(report)
        except (json.JSONDecodeError, ValueError) as exc:
            raise RuntimeError("stored learning cycle is not valid canonical JSON") from exc
        if digest != row["content_hash"]:
            raise RuntimeError("stored learning cycle digest mismatch")
        return {
            "cycle_id": row["cycle_id"],
            "content_hash": digest,
            "report": report,
            "created_at": row["created_at"],
        }

    def list_cycles(self, limit: int = 50) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        with self.engine.connect() as connection:
            rows = connection.execute(text(f"""
                SELECT cycle_id, content_hash, report_json, created_at
                FROM {self.TABLE}
                ORDER BY created_at DESC, cycle_id ASC LIMIT :limit
            """), {"limit": limit}).mappings().all()
        results = []
        for row in rows:
            item = self.get_cycle(row["cycle_id"])
            if item is None:
                raise RuntimeError("learning cycle disappeared during listing")
            results.append(item)
        return results
