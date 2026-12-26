"""Shared PostgreSQL implementation of the single-use approval store contract."""
from __future__ import annotations

import json
import math
import re
import time
from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from approval_store import _canonical_digest

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$")
_TOOL = re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")
_MAX_TTL_SECONDS = 7 * 24 * 60 * 60
_PUBLIC_FIELDS = (
    "request_id,tool_name,actor_role,requested_by,status,requested_at,"
    "expires_at,decided_by,decided_role,decided_at,decision_reason,consumed_at"
)


class PostgreSQLApprovalStore:
    """PostgreSQL-backed approval store compatible with AuthenticatedApprovalService."""

    def __init__(self, database_url: str, *, engine: Engine | None = None):
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
            raise ValueError("PostgreSQLApprovalStore requires a PostgreSQL URL")
        normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace(
            "postgresql://", "postgresql+psycopg://", 1
        )
        self.engine = engine or create_engine(normalized, pool_pre_ping=True, future=True)
        self._owns_engine = engine is None

    @staticmethod
    def initialize_schema(engine: Engine) -> None:
        """Test helper. Production schema is provisioned with the SQL migration."""
        with engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_tool_approvals (
                    request_id VARCHAR(36) PRIMARY KEY,
                    tool_name VARCHAR(64) NOT NULL,
                    actor_role VARCHAR(128) NOT NULL,
                    requested_by VARCHAR(128) NOT NULL,
                    arguments_digest CHAR(64) NOT NULL
                        CHECK (arguments_digest ~ '^[a-f0-9]{64}$'),
                    definition_digest CHAR(64) NOT NULL
                        CHECK (definition_digest ~ '^[a-f0-9]{64}$'),
                    status VARCHAR(16) NOT NULL CHECK (
                        status IN ('pending','approved','rejected','expired','consumed')
                    ),
                    requested_at DOUBLE PRECISION NOT NULL,
                    expires_at DOUBLE PRECISION NOT NULL,
                    decided_by VARCHAR(128),
                    decided_role VARCHAR(32),
                    decided_at DOUBLE PRECISION,
                    decision_reason VARCHAR(500),
                    consumed_at DOUBLE PRECISION,
                    CHECK (expires_at > requested_at)
                )
            """))
            connection.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_geolink_tool_approvals_status_expiry
                ON geolink_tool_approvals(status, expires_at)
            """))
            connection.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_geolink_tool_approvals_requested_at
                ON geolink_tool_approvals(requested_at DESC)
            """))

    @staticmethod
    def _timestamp(now: float | None) -> float:
        value = float(now if now is not None else time.time())
        if not math.isfinite(value):
            raise ValueError("now must be finite")
        return value

    def create_request(
        self, *, tool_name: str, actor_role: str, requested_by: str,
        arguments: Mapping[str, Any], definition: Mapping[str, Any],
        ttl_seconds: int = 900, now: float | None = None,
    ) -> dict[str, Any]:
        if not isinstance(tool_name, str) or not _TOOL.fullmatch(tool_name):
            raise ValueError("invalid tool name")
        if not isinstance(actor_role, str) or not actor_role.strip() or len(actor_role) > 128:
            raise ValueError("actor_role is required")
        if not isinstance(requested_by, str) or not _ID.fullmatch(requested_by):
            raise ValueError("requested_by must be a trusted identity identifier")
        if not isinstance(arguments, Mapping) or not isinstance(definition, Mapping):
            raise ValueError("arguments and definition must be objects")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 1 <= ttl_seconds <= _MAX_TTL_SECONDS:
            raise ValueError("ttl_seconds must be between 1 second and 7 days")
        timestamp = self._timestamp(now)
        args_digest = _canonical_digest(dict(arguments))
        definition_digest = _canonical_digest(dict(definition))
        request_id = str(uuid4())
        expires_at = timestamp + ttl_seconds
        with self.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO geolink_tool_approvals
                    (request_id,tool_name,actor_role,requested_by,arguments_digest,
                     definition_digest,status,requested_at,expires_at)
                VALUES (:id,:tool,:role,:requester,:args,:definition,
                        'pending',:requested,:expires)
            """), {
                "id": request_id, "tool": tool_name, "role": actor_role,
                "requester": requested_by, "args": args_digest,
                "definition": definition_digest, "requested": timestamp,
                "expires": expires_at,
            })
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
        if decided_role != "admin":
            return {"ok": False, "status": "denied"}
        if not isinstance(reason, str) or len(reason) > 500:
            return {"ok": False, "status": "invalid"}
        timestamp = self._timestamp(now)
        with self.engine.begin() as connection:
            row = connection.execute(text("""
                SELECT * FROM geolink_tool_approvals
                WHERE request_id=:id FOR UPDATE
            """), {"id": request_id}).mappings().first()
            if row is None:
                return {"ok": False, "status": "not_found"}
            if row["status"] != "pending":
                return {"ok": False, "status": row["status"]}
            if row["expires_at"] <= timestamp:
                connection.execute(text("""
                    UPDATE geolink_tool_approvals SET status='expired'
                    WHERE request_id=:id AND status='pending'
                """), {"id": request_id})
                return {"ok": False, "status": "expired"}
            if row["requested_by"] == decided_by:
                return {"ok": False, "status": "self_approval_denied"}
            status = "approved" if decision == "approve" else "rejected"
            connection.execute(text("""
                UPDATE geolink_tool_approvals
                SET status=:status, decided_by=:by, decided_role=:role,
                    decided_at=:at, decision_reason=:reason
                WHERE request_id=:id AND status='pending'
            """), {
                "status": status, "by": decided_by, "role": decided_role,
                "at": timestamp, "reason": reason, "id": request_id,
            })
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
        timestamp = self._timestamp(now)
        with self.engine.begin() as connection:
            row = connection.execute(text("""
                SELECT * FROM geolink_tool_approvals
                WHERE request_id=:id FOR UPDATE
            """), {"id": request_id}).mappings().first()
            if row is None:
                return {"ok": False, "status": "not_found"}
            if row["status"] in {"pending", "approved"} and row["expires_at"] <= timestamp:
                connection.execute(text("""
                    UPDATE geolink_tool_approvals SET status='expired'
                    WHERE request_id=:id AND status IN ('pending','approved')
                """), {"id": request_id})
                return {"ok": False, "status": "expired"}
            if row["status"] != "approved":
                return {"ok": False, "status": row["status"]}
            if (
                row["tool_name"] != tool_name or row["actor_role"] != actor_role
                or row["requested_by"] != actor_id
                or row["arguments_digest"] != args_digest
                or row["definition_digest"] != definition_digest
            ):
                return {"ok": False, "status": "binding_mismatch"}
            updated = connection.execute(text("""
                UPDATE geolink_tool_approvals
                SET status='consumed', consumed_at=:now
                WHERE request_id=:id AND status='approved' AND expires_at>:now
            """), {"id": request_id, "now": timestamp})
            if updated.rowcount != 1:
                return {"ok": False, "status": "replayed"}
        return {"ok": True, "status": "consumed", "request_id": request_id}

    def consume_and_activate_portable_skill(
        self, request_id: str, *, tool_name: str, actor_role: str,
        actor_id: str, arguments: Mapping[str, Any], definition: Mapping[str, Any],
        skill_name: str, content_sha256: str, now: float | None = None,
    ) -> dict[str, Any]:
        """Atomically consume a skill approval and activate its catalog row."""
        if not isinstance(request_id, str) or not _ID.fullmatch(request_id):
            return {"ok": False, "status": "invalid"}
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            return {"ok": False, "status": "invalid"}
        try:
            args_digest = _canonical_digest(dict(arguments))
            definition_digest = _canonical_digest(dict(definition))
        except (TypeError, ValueError):
            return {"ok": False, "status": "invalid"}
        if (
            not isinstance(skill_name, str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?", skill_name)
            or not isinstance(content_sha256, str)
            or not re.fullmatch(r"[a-f0-9]{64}", content_sha256)
        ):
            return {"ok": False, "status": "invalid"}
        timestamp = self._timestamp(now)
        with self.engine.begin() as connection:
            approval = connection.execute(text("""
                SELECT * FROM geolink_tool_approvals
                WHERE request_id=:id FOR UPDATE
            """), {"id": request_id}).mappings().first()
            if approval is None:
                return {"ok": False, "status": "not_found"}
            if approval["status"] in {"pending", "approved"} and approval["expires_at"] <= timestamp:
                connection.execute(text("""
                    UPDATE geolink_tool_approvals SET status='expired'
                    WHERE request_id=:id AND status IN ('pending','approved')
                """), {"id": request_id})
                return {"ok": False, "status": "expired"}
            if approval["status"] != "approved":
                return {"ok": False, "status": approval["status"]}
            if (
                approval["tool_name"] != tool_name
                or approval["actor_role"] != actor_role
                or approval["requested_by"] != actor_id
                or approval["arguments_digest"] != args_digest
                or approval["definition_digest"] != definition_digest
            ):
                return {"ok": False, "status": "binding_mismatch"}

            skill = connection.execute(text("""
                SELECT * FROM geolink_portable_skills
                WHERE skill_name=:name FOR UPDATE
            """), {"name": skill_name}).mappings().first()
            if skill is None or skill["status"] != "quarantined":
                return {"ok": False, "status": "catalog_changed"}
            if (
                skill["content_sha256"] != content_sha256
                or skill["approval_request_id"] != request_id
                or skill["approval_actor_role"] != actor_role
            ):
                return {"ok": False, "status": "catalog_changed"}

            consumed = connection.execute(text("""
                UPDATE geolink_tool_approvals
                SET status='consumed', consumed_at=:now
                WHERE request_id=:id AND status='approved' AND expires_at>:now
            """), {"id": request_id, "now": timestamp})
            if consumed.rowcount != 1:
                return {"ok": False, "status": "replayed"}
            connection.execute(text("""
                UPDATE geolink_portable_skills
                SET status='approved_for_context', instruction_context_enabled=TRUE,
                    tool_permissions_json='[]', network_access=FALSE, code_execution=FALSE,
                    approved_at=:now, updated_at=:now, version=version+1
                WHERE skill_name=:name AND content_sha256=:digest
                  AND status='quarantined' AND approval_request_id=:request
                  AND approval_actor_role=:actor
            """), {
                "now": datetime.fromtimestamp(timestamp, timezone.utc),
                "name": skill_name, "digest": content_sha256,
                "request": request_id, "actor": actor_role,
            })
            row = connection.execute(text("""
                SELECT * FROM geolink_portable_skills WHERE skill_name=:name
            """), {"name": skill_name}).mappings().one()
            result = dict(row)
            result["manifest"] = json.loads(result.pop("manifest_json"))
            result["tool_permissions"] = json.loads(result.pop("tool_permissions_json"))
        return {"ok": True, "status": result["status"], "entry": result}

    def get_or_create_pending_request(
        self, *, tool_name: str, actor_role: str, requested_by: str,
        arguments: Mapping[str, Any], definition: Mapping[str, Any],
        ttl_seconds: int = 900, now: float | None = None,
    ) -> dict[str, Any]:
        """Atomically reuse/create one exact pending request across PostgreSQL workers."""
        if not isinstance(tool_name, str) or not _TOOL.fullmatch(tool_name):
            raise ValueError("invalid tool name")
        if not isinstance(actor_role, str) or not actor_role.strip() or len(actor_role) > 128:
            raise ValueError("actor_role is required")
        if not isinstance(requested_by, str) or not _ID.fullmatch(requested_by):
            raise ValueError("requested_by must be a trusted identity identifier")
        if not isinstance(arguments, Mapping) or not isinstance(definition, Mapping):
            raise ValueError("arguments and definition must be objects")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 1 <= ttl_seconds <= _MAX_TTL_SECONDS:
            raise ValueError("ttl_seconds must be between 1 second and 7 days")
        timestamp = self._timestamp(now)
        args_digest = _canonical_digest(dict(arguments))
        definition_digest = _canonical_digest(dict(definition))
        expires_at = timestamp + ttl_seconds
        lock_digest = _canonical_digest({
            "tool": tool_name, "role": actor_role, "actor": requested_by,
            "arguments": args_digest, "definition": definition_digest,
        })
        lock_key = int.from_bytes(bytes.fromhex(lock_digest)[:8], "big", signed=True)
        with self.engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
            params = {
                "tool": tool_name, "role": actor_role, "actor": requested_by,
                "args": args_digest, "definition": definition_digest, "now": timestamp,
            }
            connection.execute(text("""
                UPDATE geolink_tool_approvals SET status='expired'
                WHERE tool_name=:tool AND actor_role=:role AND requested_by=:actor
                  AND arguments_digest=:args AND definition_digest=:definition
                  AND status='pending' AND expires_at<=:now
            """), params)
            row = connection.execute(text("""
                SELECT request_id,requested_at,expires_at FROM geolink_tool_approvals
                WHERE tool_name=:tool AND actor_role=:role AND requested_by=:actor
                  AND arguments_digest=:args AND definition_digest=:definition
                  AND status='pending' AND expires_at>:now
                ORDER BY requested_at DESC,request_id DESC LIMIT 1
            """), params).mappings().first()
            created = False
            if row is None:
                request_id = str(uuid4())
                connection.execute(text("""
                    INSERT INTO geolink_tool_approvals
                    (request_id,tool_name,actor_role,requested_by,arguments_digest,
                     definition_digest,status,requested_at,expires_at)
                    VALUES (:id,:tool,:role,:actor,:args,:definition,
                            'pending',:requested,:expires)
                """), {
                    **params, "id": request_id, "requested": timestamp, "expires": expires_at,
                })
                row = {"request_id": request_id, "requested_at": timestamp, "expires_at": expires_at}
                created = True
        return {
            "request_id": str(row["request_id"]), "tool_name": tool_name,
            "actor_role": actor_role, "requested_by": requested_by,
            "status": "pending", "requested_at": float(row["requested_at"]),
            "expires_at": float(row["expires_at"]), "created": created,
        }

    def find_matching_request(
        self, *, tool_name: str, actor_role: str, actor_id: str,
        arguments: Mapping[str, Any], definition: Mapping[str, Any],
        status: str = "approved", now: float | None = None,
    ) -> str | None:
        """Find a live exact-bound approval shared across independent workers."""
        if status not in {"pending", "approved"}:
            raise ValueError("status must be pending or approved")
        if (not isinstance(tool_name, str) or not _TOOL.fullmatch(tool_name)
                or not isinstance(actor_role, str) or not actor_role.strip()
                or not isinstance(actor_id, str) or not _ID.fullmatch(actor_id)
                or not isinstance(arguments, Mapping) or not isinstance(definition, Mapping)):
            return None
        try:
            args_digest = _canonical_digest(dict(arguments))
            definition_digest = _canonical_digest(dict(definition))
        except (TypeError, ValueError):
            return None
        if isinstance(now, bool):
            return None
        timestamp = float(now if now is not None else time.time())
        if not math.isfinite(timestamp):
            return None
        with self.engine.connect() as connection:
            row = connection.execute(text("""SELECT request_id FROM geolink_tool_approvals
                WHERE tool_name=:tool AND actor_role=:role AND requested_by=:actor
                  AND arguments_digest=:args AND definition_digest=:definition
                  AND status=:status AND expires_at>:now
                ORDER BY requested_at DESC, request_id DESC LIMIT 1"""), {
                    "tool": tool_name, "role": actor_role, "actor": actor_id,
                    "args": args_digest, "definition": definition_digest,
                    "status": status, "now": timestamp,
                }).first()
        return str(row[0]) if row else None

    def find_pending_request(self, **kwargs: Any) -> str | None:
        return self.find_matching_request(**kwargs, status="pending")

    def find_approved_request(self, **kwargs: Any) -> str | None:
        return self.find_matching_request(**kwargs, status="approved")

    def list_requests(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        allowed = {"pending", "approved", "rejected", "expired", "consumed"}
        if status is not None and status not in allowed:
            raise ValueError("invalid approval status")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        if status is None:
            query = f"SELECT {_PUBLIC_FIELDS} FROM geolink_tool_approvals ORDER BY requested_at DESC LIMIT :limit"
            params = {"limit": limit}
        else:
            query = f"SELECT {_PUBLIC_FIELDS} FROM geolink_tool_approvals WHERE status=:status ORDER BY requested_at DESC LIMIT :limit"
            params = {"status": status, "limit": limit}
        with self.engine.connect() as connection:
            rows = connection.execute(text(query), params).mappings().all()
        return [dict(row) for row in rows]

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(text(f"""
                SELECT {_PUBLIC_FIELDS} FROM geolink_tool_approvals
                WHERE request_id=:id
            """), {"id": request_id}).mappings().first()
        return dict(row) if row is not None else None

    def close(self) -> None:
        if self._owns_engine:
            self.engine.dispose()
