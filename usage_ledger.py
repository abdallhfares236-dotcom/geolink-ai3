"""SQLite usage ledger for model calls; never invents provider prices."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import math
import sqlite3
import time
from pathlib import Path
from typing import Any


class UsageLedgerError(RuntimeError):
    """Raised when usage data is invalid or cannot be persisted."""


class UsageLedger:
    """Append-only, idempotent record of token usage and latency.

    Costs remain unknown (None) until a verified pricing catalog is integrated.
    Prompt and response content, API keys, and arbitrary provider payloads are
    deliberately not stored.
    """

    def __init__(self, database_path: str = "data/geolink_usage.sqlite3") -> None:
        self.database_path = str(database_path)
        if self.database_path == ":memory:":
            raise ValueError("UsageLedger requires a file-backed database")
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS geolink_usage_events (
                    event_id TEXT PRIMARY KEY,
                    task_id TEXT,
                    provider TEXT NOT NULL,
                    model TEXT,
                    input_tokens INTEGER,
                    output_tokens INTEGER,
                    total_tokens INTEGER,
                    latency_ms REAL,
                    is_mock INTEGER NOT NULL,
                    estimated_cost REAL,
                    recorded_at TEXT NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_provider_time ON geolink_usage_events(provider, recorded_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_task ON geolink_usage_events(task_id)")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.database_path, timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn

    @staticmethod
    def _optional_count(value: Any, field: str) -> int | None:
        if value is None:
            return None
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise UsageLedgerError(f"{field} must be a non-negative integer or None")
        return value

    def record(self, *, event_id: str, provider: str, model: str | None = None,
               task_id: str | None = None, input_tokens: int | None = None,
               output_tokens: int | None = None, total_tokens: int | None = None,
               latency_ms: float | None = None, is_mock: bool = False) -> dict[str, Any]:
        if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 200:
            raise UsageLedgerError("event_id must be a non-empty string up to 200 characters")
        if not isinstance(provider, str) or not provider.strip() or len(provider) > 80:
            raise UsageLedgerError("provider must be a non-empty string up to 80 characters")
        for name, value in (("model", model), ("task_id", task_id)):
            if value is not None and (not isinstance(value, str) or len(value) > 200):
                raise UsageLedgerError(f"{name} must be a string up to 200 characters or None")
        if not isinstance(is_mock, bool):
            raise UsageLedgerError("is_mock must be a boolean")
        input_tokens = self._optional_count(input_tokens, "input_tokens")
        output_tokens = self._optional_count(output_tokens, "output_tokens")
        total_tokens = self._optional_count(total_tokens, "total_tokens")
        if latency_ms is not None and (
            isinstance(latency_ms, bool) or not isinstance(latency_ms, (int, float))
            or not math.isfinite(float(latency_ms)) or latency_ms < 0
        ):
            raise UsageLedgerError("latency_ms must be a finite non-negative number or None")
        if total_tokens is None and (input_tokens is not None or output_tokens is not None):
            if input_tokens is not None and output_tokens is not None:
                total_tokens = input_tokens + output_tokens
        recorded_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute("""
                INSERT OR IGNORE INTO geolink_usage_events
                (event_id, task_id, provider, model, input_tokens, output_tokens,
                 total_tokens, latency_ms, is_mock, estimated_cost, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """, (event_id, task_id, provider.strip(), model, input_tokens,
                  output_tokens, total_tokens, float(latency_ms) if latency_ms is not None else None,
                  int(is_mock), recorded_at))
            row = conn.execute("SELECT * FROM geolink_usage_events WHERE event_id=?", (event_id,)).fetchone()
        return self._decode(row)

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["is_mock"] = bool(result["is_mock"])
        return result

    def summary(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("""
                SELECT COUNT(*) AS calls,
                       COALESCE(SUM(CASE WHEN is_mock=0 THEN 1 ELSE 0 END), 0) AS live_calls,
                       COALESCE(SUM(CASE WHEN is_mock=1 THEN 1 ELSE 0 END), 0) AS mock_calls,
                       SUM(input_tokens) AS input_tokens,
                       SUM(output_tokens) AS output_tokens,
                       SUM(total_tokens) AS total_tokens,
                       SUM(estimated_cost) AS known_estimated_cost
                FROM geolink_usage_events
            """).fetchone()
        return dict(row)
