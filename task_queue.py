"""Persistent SQLite task queue with leases and idempotent enqueueing.

This queue stores JSON payloads locally. Do not put credentials or secrets in payloads.
Each claim receives a fencing token; heartbeat/complete/fail require that token.
Public get/list views do not expose the token. This is not a sandbox or a distributed
multi-host queue; use a shared transactional backend before scaling across hosts.
"""
from __future__ import annotations

from contextlib import closing
import json
import sqlite3
import time
from pathlib import Path
from typing import Any
from uuid import uuid4


class TaskQueueError(RuntimeError):
    """Base error for queue operations."""


class LeaseError(TaskQueueError):
    """Raised when a worker no longer owns a valid task lease."""


class SQLiteTaskQueue:
    def __init__(self, database_path: str = "data/geolink_jobs.sqlite3", max_payload_bytes: int = 256 * 1024) -> None:
        self.database_path = str(database_path)
        if self.database_path == ":memory:":
            raise ValueError("SQLiteTaskQueue requires a file-backed database for durable operation")
        self.max_payload_bytes = max(1024, min(int(max_payload_bytes), 1024 * 1024))
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.database_path, timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _initialize(self) -> None:
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS geolink_jobs (
                    id TEXT PRIMARY KEY,
                    task_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('queued','running','completed','failed')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL,
                    available_at REAL NOT NULL,
                    lease_owner TEXT,
                    lease_until REAL,
                    result_json TEXT,
                    last_error TEXT,
                    idempotency_key TEXT UNIQUE,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_geolink_jobs_ready "
                "ON geolink_jobs(status, available_at, created_at)"
            )
            columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(geolink_jobs)").fetchall()
            }
            if "lease_token" not in columns:
                conn.execute("ALTER TABLE geolink_jobs ADD COLUMN lease_token TEXT")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_geolink_jobs_lease "
                "ON geolink_jobs(status, lease_until)"
            )

    @staticmethod
    def _decode(
        row: sqlite3.Row | None,
        *,
        include_lease_token: bool = False,
    ) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        lease_token = item.pop("lease_token", None)
        if include_lease_token:
            item["lease_token"] = lease_token
        item["payload"] = json.loads(item.pop("payload_json"))
        result = item.pop("result_json")
        item["result"] = json.loads(result) if result is not None else None
        return item

    def enqueue(
        self,
        task_type: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        max_attempts: int = 3,
        delay_seconds: float = 0,
    ) -> dict[str, Any]:
        if not isinstance(task_type, str) or not task_type.strip() or len(task_type) > 100:
            raise ValueError("task_type must be a non-empty string of at most 100 characters")
        if not isinstance(payload, dict):
            raise ValueError("payload must be a JSON object")
        if idempotency_key is not None and (
            not isinstance(idempotency_key, str) or not idempotency_key.strip()
            or len(idempotency_key) > 200
        ):
            raise ValueError("idempotency_key must be a non-empty string of at most 200 characters")
        if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20")
        try:
            payload_json = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise ValueError("payload must contain JSON-compatible values") from exc
        if len(payload_json.encode("utf-8")) > self.max_payload_bytes:
            raise ValueError("payload exceeds configured size limit")

        now = time.time()
        job_id = uuid4().hex
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if idempotency_key is not None:
                existing = conn.execute(
                    "SELECT * FROM geolink_jobs WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing is not None:
                    conn.commit()
                    return {"created": False, "job": self._decode(existing)}
            conn.execute(
                """
                INSERT INTO geolink_jobs (
                    id, task_type, payload_json, status, attempts, max_attempts,
                    available_at, idempotency_key, created_at, updated_at
                ) VALUES (?, ?, ?, 'queued', 0, ?, ?, ?, ?, ?)
                """,
                (job_id, task_type.strip(), payload_json, max_attempts,
                 now + max(0.0, float(delay_seconds)), idempotency_key, now, now),
            )
            row = conn.execute("SELECT * FROM geolink_jobs WHERE id = ?", (job_id,)).fetchone()
            conn.commit()
        return {"created": True, "job": self._decode(row)}

    def claim_next(
        self,
        worker_id: str,
        lease_seconds: float = 60.0,
        task_types: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any] | None:
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 120:
            raise ValueError("worker_id must be a non-empty string of at most 120 characters")
        if task_types is not None:
            if not isinstance(task_types, (list, tuple)) or not task_types:
                raise ValueError("task_types must be a non-empty list or tuple when provided")
            if any(not isinstance(item, str) or not item.strip() for item in task_types):
                raise ValueError("task_types must contain non-empty strings")
            task_types = tuple(dict.fromkeys(item.strip() for item in task_types))
        lease = max(1.0, min(float(lease_seconds), 3600.0))
        now = time.time()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                UPDATE geolink_jobs
                SET status='failed', lease_owner=NULL, lease_until=NULL, lease_token=NULL,
                    last_error='worker lease expired; retry limit reached', updated_at=?
                WHERE status='running' AND lease_until <= ? AND attempts >= max_attempts
                """,
                (now, now),
            )
            type_filter = ""
            query_args: list[Any] = [now, now]
            if task_types is not None:
                placeholders = ",".join("?" for _ in task_types)
                type_filter = f" AND task_type IN ({placeholders})"
                query_args.extend(task_types)
            row = conn.execute(
                f"""
                SELECT * FROM geolink_jobs
                WHERE (
                    (status='queued' AND available_at <= ?)
                    OR (status='running' AND lease_until <= ? AND attempts < max_attempts)
                ){type_filter}
                ORDER BY available_at ASC, created_at ASC
                LIMIT 1
                """,
                query_args,
            ).fetchone()
            if row is None:
                conn.commit()
                return None
            lease_token = uuid4().hex
            conn.execute(
                """
                UPDATE geolink_jobs
                SET status='running', attempts=attempts+1, lease_owner=?,
                    lease_until=?, lease_token=?, updated_at=?
                WHERE id=?
                """,
                (worker_id, now + lease, lease_token, now, row["id"]),
            )
            claimed = conn.execute("SELECT * FROM geolink_jobs WHERE id=?", (row["id"],)).fetchone()
            conn.commit()
        return self._decode(claimed, include_lease_token=True)

    @staticmethod
    def _validate_lease_token(lease_token: str | None) -> None:
        if lease_token is None:
            raise LeaseError("a fencing lease_token is required for lease operations")
        if (
            not isinstance(lease_token, str) or not lease_token.strip()
            or len(lease_token) > 120
        ):
            raise ValueError("lease_token must be a non-empty string of at most 120 characters")

    def heartbeat(
        self,
        job_id: str,
        worker_id: str,
        lease_seconds: float = 60.0,
        *,
        lease_token: str | None = None,
    ) -> bool:
        self._validate_lease_token(lease_token)
        lease = max(1.0, min(float(lease_seconds), 3600.0))
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            cur = conn.execute(
                """
                UPDATE geolink_jobs SET lease_until=?, updated_at=?
                WHERE id=? AND status='running' AND lease_owner=?
                  AND (? IS NULL OR lease_token=?) AND lease_until > ?
                """,
                (now + lease, now, job_id, worker_id, lease_token, lease_token, now),
            )
            conn.commit()
            return cur.rowcount == 1

    def complete(
        self,
        job_id: str,
        worker_id: str,
        result: Any = None,
        *,
        lease_token: str | None = None,
    ) -> dict[str, Any]:
        self._validate_lease_token(lease_token)
        try:
            result_json = json.dumps(result, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("result must be JSON-compatible") from exc
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            cur = conn.execute(
                """
                UPDATE geolink_jobs
                SET status='completed', result_json=?, lease_owner=NULL,
                    lease_until=NULL, lease_token=NULL, updated_at=?
                WHERE id=? AND status='running' AND lease_owner=?
                  AND (? IS NULL OR lease_token=?) AND lease_until > ?
                """,
                (result_json, now, job_id, worker_id, lease_token, lease_token, now),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise LeaseError("worker does not own a valid lease for this job")
            row = conn.execute("SELECT * FROM geolink_jobs WHERE id=?", (job_id,)).fetchone()
            conn.commit()
        return self._decode(row) or {}

    def release_claim(
        self,
        job_id: str,
        worker_id: str,
        *,
        lease_token: str,
        retry_delay_seconds: float = 60.0,
        reason: str,
    ) -> dict[str, Any]:
        """Return a pre-execution deferral to the queue without consuming an attempt."""
        self._validate_lease_token(lease_token)
        try:
            delay = float(retry_delay_seconds)
        except (TypeError, ValueError) as exc:
            raise ValueError("retry_delay_seconds must be between 0 and 3600") from exc
        if isinstance(retry_delay_seconds, bool) or not 0 <= delay <= 3600:
            raise ValueError("retry_delay_seconds must be between 0 and 3600")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
            raise ValueError("reason must contain 1-1000 characters")
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            row = conn.execute(
                """
                SELECT * FROM geolink_jobs
                WHERE id=? AND status='running' AND lease_owner=?
                  AND lease_token=? AND lease_until > ?
                """,
                (job_id, worker_id, lease_token, now),
            ).fetchone()
            if row is None:
                conn.rollback()
                raise LeaseError("worker does not own a valid lease for this job")
            conn.execute(
                """
                UPDATE geolink_jobs
                SET status='queued', attempts=MAX(0, attempts-1),
                    available_at=?, last_error=?, lease_owner=NULL,
                    lease_until=NULL, lease_token=NULL, updated_at=?
                WHERE id=? AND status='running' AND lease_owner=? AND lease_token=?
                """,
                (now + delay, reason[:1000], now, job_id, worker_id, lease_token),
            )
            updated = conn.execute("SELECT * FROM geolink_jobs WHERE id=?", (job_id,)).fetchone()
            conn.commit()
        return self._decode(updated) or {}

    def fail(
        self,
        job_id: str,
        worker_id: str,
        error: str,
        *,
        retry_delay_seconds: float = 0,
        retryable: bool = True,
        lease_token: str | None = None,
    ) -> dict[str, Any]:
        self._validate_lease_token(lease_token)
        if not isinstance(retryable, bool):
            raise ValueError("retryable must be a boolean")
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            row = conn.execute(
                """
                SELECT * FROM geolink_jobs
                WHERE id=? AND status='running' AND lease_owner=?
                  AND (? IS NULL OR lease_token=?) AND lease_until > ?
                """,
                (job_id, worker_id, lease_token, lease_token, now),
            ).fetchone()
            if row is None:
                conn.rollback()
                raise LeaseError("worker does not own a valid lease for this job")
            retry = retryable and row["attempts"] < row["max_attempts"]
            status = "queued" if retry else "failed"
            conn.execute(
                """
                UPDATE geolink_jobs
                SET status=?, available_at=?, last_error=?, lease_owner=NULL,
                    lease_until=NULL, lease_token=NULL, updated_at=?
                WHERE id=?
                """,
                (status, now + max(0.0, float(retry_delay_seconds)),
                 str(error)[:1000], now, job_id),
            )
            updated = conn.execute("SELECT * FROM geolink_jobs WHERE id=?", (job_id,)).fetchone()
            conn.commit()
        return self._decode(updated) or {}

    def get(self, job_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM geolink_jobs WHERE id=?", (job_id,)).fetchone()
        return self._decode(row)

    def get_by_idempotency_key(self, idempotency_key: str) -> dict[str, Any] | None:
        """Look up a durable job by its stable idempotency key."""
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200:
            raise ValueError("idempotency_key must be a non-empty string of at most 200 characters")
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM geolink_jobs WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
        return self._decode(row)

    def list_jobs(self, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 500))
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM geolink_jobs ORDER BY created_at DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        return [self._decode(row) for row in rows if row is not None]
