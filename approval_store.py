"""Durable, single-use human approval records for sensitive tool calls.

The store trusts its caller to authenticate approver identities. It does not
provide authentication, a user interface, or an identity provider.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator, Mapping
from uuid import uuid4


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$")
_TOOL = re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")
_MAX_CANONICAL_BYTES = 128 * 1024
_MAX_TTL_SECONDS = 7 * 24 * 60 * 60


_PREVIEW_SAFE_TEXT_KEYS = {"method", "format", "mode", "operation", "status", "provider", "model"}
_PREVIEW_SAFE_NUMBER_KEYS = {"count", "limit", "offset", "max_rows", "max_tokens", "timeout_seconds", "temperature"}
_PREVIEW_SAFE_BOOL_KEYS = {"enabled", "dry_run", "recursive"}


def _safe_arguments_preview(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Use a strict allowlist: unknown free-form values are never exposed."""
    preview: dict[str, Any] = {}
    for key, value in list(arguments.items())[:30]:
        name = str(key)[:80]
        normalized = name.lower()
        if normalized in _PREVIEW_SAFE_TEXT_KEYS and isinstance(value, str):
            # Only short enum-like labels; URLs, paths and free-form text are hidden.
            if len(value) <= 40 and re.fullmatch(r"[A-Za-z0-9_.+-]+", value):
                preview[name] = value
            else:
                preview[name] = "[HIDDEN]"
        elif normalized in _PREVIEW_SAFE_NUMBER_KEYS and isinstance(value, (int, float)) and not isinstance(value, bool):
            preview[name] = value if math.isfinite(float(value)) else "[HIDDEN]"
        elif normalized in _PREVIEW_SAFE_BOOL_KEYS and isinstance(value, bool):
            preview[name] = value
        elif isinstance(value, Mapping):
            preview[name] = {"type": "object", "field_count": min(len(value), 100)}
        elif isinstance(value, (list, tuple)):
            preview[name] = {"type": "array", "item_count": min(len(value), 100)}
        else:
            preview[name] = "[HIDDEN]"
    return preview


def _canonical_digest(value: Any) -> str:
    try:
        encoded = json.dumps(
            value, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise ValueError("approval data must be finite JSON-compatible data") from None
    if len(encoded) > _MAX_CANONICAL_BYTES:
        raise ValueError("approval data exceeds the configured size limit")
    return hashlib.sha256(encoded).hexdigest()


class ApprovalStore:
    """SQLite-backed approvals bound to one actor, tool contract and argument set."""

    def __init__(self, database_path: str) -> None:
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path is required")
        if database_path == ":memory:":
            raise ValueError("a file-backed database is required for durable approvals")
        self.database_path = database_path
        Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS geolink_tool_approvals (
                    request_id TEXT PRIMARY KEY,
                    tool_name TEXT NOT NULL,
                    actor_role TEXT NOT NULL,
                    requested_by TEXT NOT NULL,
                    arguments_digest TEXT NOT NULL,
                    definition_digest TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN ('pending','approved','rejected','expired','consumed')
                    ),
                    requested_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    decided_by TEXT,
                    decided_role TEXT,
                    decided_at REAL,
                    decision_reason TEXT,
                    consumed_at REAL,
                    arguments_preview_json TEXT NOT NULL DEFAULT '{}'
                )
            """)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(geolink_tool_approvals)").fetchall()}
            if "arguments_preview_json" not in columns:
                conn.execute("ALTER TABLE geolink_tool_approvals ADD COLUMN arguments_preview_json TEXT NOT NULL DEFAULT '{}'")
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_geolink_approvals_status_expiry
                ON geolink_tool_approvals(status, expires_at)
            """)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.database_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def definition_payload(definition: Any) -> dict[str, Any]:
        schema = definition.input_schema
        def thaw(value: Any) -> Any:
            if isinstance(value, Mapping):
                return {str(k): thaw(v) for k, v in value.items()}
            if isinstance(value, (list, tuple)):
                return [thaw(v) for v in value]
            return value
        return {
            "name": definition.name,
            "description": definition.description,
            "permission": definition.permission,
            "requires_approval": definition.requires_approval,
            "idempotent": definition.idempotent,
            "input_schema": thaw(schema),
        }

    def create_request(
        self, *, tool_name: str, actor_role: str, requested_by: str,
        arguments: Mapping[str, Any], definition: Mapping[str, Any],
        ttl_seconds: int = 900, now: float | None = None,
    ) -> dict[str, Any]:
        if not isinstance(tool_name, str) or not _TOOL.fullmatch(tool_name):
            raise ValueError("invalid tool name")
        if not isinstance(actor_role, str) or not actor_role.strip():
            raise ValueError("actor_role is required")
        if not isinstance(requested_by, str) or not _ID.fullmatch(requested_by):
            raise ValueError("requested_by must be a trusted identity identifier")
        if not isinstance(arguments, Mapping) or not isinstance(definition, Mapping):
            raise ValueError("arguments and definition must be objects")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 1 <= ttl_seconds <= _MAX_TTL_SECONDS:
            raise ValueError("ttl_seconds must be between 1 second and 7 days")
        timestamp = float(now if now is not None else time.time())
        if not math.isfinite(timestamp):
            raise ValueError("now must be finite")
        args_digest = _canonical_digest(dict(arguments))
        definition_digest = _canonical_digest(dict(definition))
        request_id = str(uuid4())
        expires_at = timestamp + ttl_seconds
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""
                INSERT INTO geolink_tool_approvals
                (request_id,tool_name,actor_role,requested_by,arguments_digest,
                 definition_digest,status,requested_at,expires_at,arguments_preview_json)
                VALUES (?,?,?,?,?,?,'pending',?,?,?)
            """, (request_id, tool_name, actor_role, requested_by,
                  args_digest, definition_digest, timestamp, expires_at,
                  json.dumps(_safe_arguments_preview(arguments), ensure_ascii=False)))
        return {
            "request_id": request_id, "tool_name": tool_name, "actor_role": actor_role,
            "requested_by": requested_by, "status": "pending",
            "requested_at": timestamp, "expires_at": expires_at,
            "arguments_digest": args_digest, "definition_digest": definition_digest,
        }

    def decide(
        self, request_id: str, *, decision: str, decided_by: str,
        decided_role: str, reason: str = "", now: float | None = None,
    ) -> dict[str, Any]:
        if not isinstance(request_id, str) or not _ID.fullmatch(request_id):
            return {"ok": False, "status": "invalid"}
        if not isinstance(decision, str) or decision not in {"approve", "reject"}:
            return {"ok": False, "status": "invalid"}
        if not isinstance(decided_by, str) or not _ID.fullmatch(decided_by):
            return {"ok": False, "status": "invalid"}
        if not isinstance(decided_role, str) or decided_role != "admin":
            return {"ok": False, "status": "denied"}
        if not isinstance(reason, str) or len(reason) > 500:
            return {"ok": False, "status": "invalid"}
        timestamp = float(now if now is not None else __import__("time").time())
        if not math.isfinite(timestamp):
            return {"ok": False, "status": "invalid"}
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM geolink_tool_approvals WHERE request_id=?",
                (request_id,),
            ).fetchone()
            if row is None:
                return {"ok": False, "status": "not_found"}
            if row["status"] != "pending":
                return {"ok": False, "status": row["status"]}
            if row["expires_at"] <= timestamp:
                conn.execute(
                    "UPDATE geolink_tool_approvals SET status='expired' WHERE request_id=? AND status='pending'",
                    (request_id,),
                )
                return {"ok": False, "status": "expired"}
            if row["requested_by"] == decided_by:
                return {"ok": False, "status": "self_approval_denied"}
            status = "approved" if decision == "approve" else "rejected"
            conn.execute("""
                UPDATE geolink_tool_approvals
                SET status=?, decided_by=?, decided_role=?, decided_at=?, decision_reason=?
                WHERE request_id=? AND status='pending'
            """, (status, decided_by, decided_role, timestamp, reason, request_id))
        return {"ok": True, "status": status, "request_id": request_id}

    def consume(
        self, request_id: str, *, tool_name: str, actor_role: str,
        actor_id: str, arguments: Mapping[str, Any],
        definition: Mapping[str, Any], now: float | None = None,
    ) -> dict[str, Any]:
        if not isinstance(request_id, str) or not _ID.fullmatch(request_id):
            return {"ok": False, "status": "invalid"}
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            return {"ok": False, "status": "invalid"}
        try:
            args_digest = _canonical_digest(dict(arguments))
            definition_digest = _canonical_digest(dict(definition))
        except (TypeError, ValueError):
            return {"ok": False, "status": "invalid"}
        timestamp = float(now if now is not None else __import__("time").time())
        if not math.isfinite(timestamp):
            return {"ok": False, "status": "invalid"}
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM geolink_tool_approvals WHERE request_id=?",
                (request_id,),
            ).fetchone()
            if row is None:
                return {"ok": False, "status": "not_found"}
            if row["status"] in {"pending", "approved"} and row["expires_at"] <= timestamp:
                conn.execute(
                    """UPDATE geolink_tool_approvals SET status='expired'
                       WHERE request_id=? AND status IN ('pending','approved')""",
                    (request_id,),
                )
                return {"ok": False, "status": "expired"}
            if row["status"] != "approved":
                return {"ok": False, "status": row["status"]}
            if (
                row["tool_name"] != tool_name
                or row["actor_role"] != actor_role
                or row["requested_by"] != actor_id
                or row["arguments_digest"] != args_digest
                or row["definition_digest"] != definition_digest
            ):
                return {"ok": False, "status": "binding_mismatch"}
            updated = conn.execute("""
                UPDATE geolink_tool_approvals
                SET status='consumed', consumed_at=?
                WHERE request_id=? AND status='approved' AND expires_at>?
            """, (timestamp, request_id, timestamp))
            if updated.rowcount != 1:
                return {"ok": False, "status": "replayed"}
        return {"ok": True, "status": "consumed", "request_id": request_id}

    def _find_matching_request(
        self, *, tool_name: str, actor_role: str, actor_id: str,
        arguments: Mapping[str, Any], definition: Mapping[str, Any],
        status: str, now: float | None = None,
    ) -> str | None:
        if status not in {"pending", "approved"}:
            return None
        if (not isinstance(tool_name, str) or not _TOOL.fullmatch(tool_name)
                or not isinstance(actor_role, str) or not actor_role
                or not isinstance(actor_id, str) or not _ID.fullmatch(actor_id)
                or not isinstance(arguments, Mapping) or not isinstance(definition, Mapping)):
            return None
        try:
            args_digest = _canonical_digest(dict(arguments))
            definition_digest = _canonical_digest(dict(definition))
        except (TypeError, ValueError):
            return None
        timestamp = float(now if now is not None else time.time())
        if not math.isfinite(timestamp):
            return None
        with self._connection() as conn:
            row = conn.execute(
                """SELECT request_id FROM geolink_tool_approvals
                   WHERE tool_name=? AND actor_role=? AND requested_by=?
                     AND arguments_digest=? AND definition_digest=?
                     AND status=? AND expires_at>?
                   ORDER BY requested_at ASC LIMIT 1""",
                (tool_name, actor_role, actor_id, args_digest,
                 definition_digest, status, timestamp),
            ).fetchone()
        return str(row["request_id"]) if row else None

    def find_pending_request(
        self, *, tool_name: str, actor_role: str, actor_id: str,
        arguments: Mapping[str, Any], definition: Mapping[str, Any],
    ) -> str | None:
        return self._find_matching_request(
            tool_name=tool_name, actor_role=actor_role, actor_id=actor_id,
            arguments=arguments, definition=definition, status="pending",
        )

    def find_approved_request(
        self, *, tool_name: str, actor_role: str, actor_id: str,
        arguments: Mapping[str, Any], definition: Mapping[str, Any],
    ) -> str | None:
        return self._find_matching_request(
            tool_name=tool_name, actor_role=actor_role, actor_id=actor_id,
            arguments=arguments, definition=definition, status="approved",
        )

    def list_requests(
        self, *, status: str | None = None, limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List bounded approval metadata without exposing argument or definition digests."""
        allowed_statuses = {"pending", "approved", "rejected", "expired", "consumed"}
        if status is not None and status not in allowed_statuses:
            raise ValueError("invalid approval status")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        fields = (
            "request_id,tool_name,actor_role,requested_by,status,requested_at,"
            "expires_at,decided_by,decided_role,decided_at,decision_reason,consumed_at,"
            "arguments_preview_json"
        )
        query = f"SELECT {fields} FROM geolink_tool_approvals"
        params: tuple[Any, ...] = ()
        if status is not None:
            query += " WHERE status=?"
            params = (status,)
        query += " ORDER BY requested_at DESC LIMIT ?"
        params += (limit,)
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        results = []
        for row in rows:
            item = dict(row)
            item["arguments_preview"] = json.loads(item.pop("arguments_preview_json", "{}") or "{}")
            results.append(item)
        return results

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        with self._connection() as conn:
            row = conn.execute(
                """SELECT request_id,tool_name,actor_role,requested_by,status,
                          requested_at,expires_at,decided_by,decided_role,decided_at,
                          decision_reason,consumed_at,arguments_preview_json
                   FROM geolink_tool_approvals WHERE request_id=?""",
                (request_id,),
            ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["arguments_preview"] = json.loads(item.pop("arguments_preview_json", "{}") or "{}")
        return item
