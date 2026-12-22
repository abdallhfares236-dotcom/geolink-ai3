"""Task-scoped PostgreSQL provider approvals for governed cloud model workers.

The store is a trusted policy boundary, not an identity provider. Only an
authenticated administrative service may call grant() or revoke(). Task payloads
supply only the task identifier used to look up an independently stored approval.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.engine import Engine

from provider_approval import TrustedProviderApproval

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")
_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_PROVIDER = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_MAX_TTL_SECONDS = 7 * 24 * 60 * 60


class ProviderApprovalConflict(RuntimeError):
    """Raised when a task already has an active or previously issued approval."""


class PostgreSQLProviderApprovalStore:
    """Shared, expiring task-scoped approvals for independent worker hosts."""

    def __init__(self, database_url: str, *, engine: Engine | None = None) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
            raise ValueError("PostgreSQLProviderApprovalStore requires a PostgreSQL URL")
        normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace(
            "postgresql://", "postgresql+psycopg://", 1
        )
        self.engine = engine or create_engine(normalized, pool_pre_ping=True, future=True)
        self._owns_engine = engine is None
        with self.engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_provider_approvals (
                    task_id VARCHAR(128) PRIMARY KEY,
                    approval_id VARCHAR(120) NOT NULL UNIQUE,
                    approved_by VARCHAR(120) NOT NULL,
                    allowed_providers_json TEXT NOT NULL,
                    allowed_models_json TEXT NOT NULL,
                    allow_paid_calls BOOLEAN NOT NULL DEFAULT FALSE,
                    allow_free_calls BOOLEAN NOT NULL DEFAULT FALSE,
                    status VARCHAR(16) NOT NULL
                        CHECK (status IN ('approved','revoked','expired')),
                    reason VARCHAR(500) NOT NULL DEFAULT '',
                    created_at DOUBLE PRECISION NOT NULL,
                    expires_at DOUBLE PRECISION NOT NULL,
                    revoked_at DOUBLE PRECISION,
                    revoked_by VARCHAR(120)
                )
            """))
            connection.execute(text("""
                ALTER TABLE geolink_provider_approvals
                ADD COLUMN IF NOT EXISTS revoked_by VARCHAR(120)
            """))
            task_id_length = connection.execute(text("""
                SELECT character_maximum_length
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'geolink_provider_approvals'
                  AND column_name = 'task_id'
            """)).scalar_one_or_none()
            if task_id_length is not None and task_id_length < 128:
                connection.execute(text("""
                    ALTER TABLE geolink_provider_approvals
                    ALTER COLUMN task_id TYPE VARCHAR(128)
                """))
            connection.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_geolink_provider_approvals_status_expiry
                ON geolink_provider_approvals(status, expires_at)
            """))

    @staticmethod
    def _identifier(value: Any, name: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{name} must be a valid identifier")
        return value

    @staticmethod
    def _allowlist(values: Iterable[str], pattern: re.Pattern[str], name: str) -> tuple[str, ...]:
        if isinstance(values, (str, bytes)):
            raise ValueError(f"{name} must be a collection, not a string")
        try:
            items = tuple(sorted(set(values)))
        except TypeError:
            raise ValueError(f"{name} must be an iterable") from None
        if not items or any(not isinstance(item, str) or not pattern.fullmatch(item) for item in items):
            raise ValueError(f"{name} must contain valid non-empty identifiers")
        return items

    def grant(
        self,
        *,
        approval_id: str,
        task_id: str,
        approved_by: str,
        allowed_providers: Iterable[str],
        allowed_models: Iterable[str],
        allow_paid_calls: bool = False,
        allow_free_calls: bool = False,
        ttl_seconds: int = 900,
        reason: str = "",
    ) -> dict[str, Any]:
        """Create an approval after the caller has authenticated an administrator."""
        approval_id = self._identifier(approval_id, "approval_id")
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise ValueError("task_id must be a valid identifier of at most 128 characters")
        approved_by = self._identifier(approved_by, "approved_by")
        providers = self._allowlist(allowed_providers, _PROVIDER, "allowed_providers")
        models = self._allowlist(allowed_models, _MODEL, "allowed_models")
        if not isinstance(allow_paid_calls, bool) or not isinstance(allow_free_calls, bool):
            raise ValueError("approval permissions must be booleans")
        if not (allow_paid_calls or allow_free_calls):
            raise ValueError("approval must explicitly allow paid or free calls")
        if providers != ("openrouter",) or allow_paid_calls or not allow_free_calls:
            raise ValueError(
                "this PostgreSQL approval store currently supports only free-only OpenRouter calls"
            )
        if any(not model.endswith(":free") or model == "explicit-model:free" for model in models):
            raise ValueError("approved OpenRouter models must be explicit free model identifiers")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 1 <= ttl_seconds <= _MAX_TTL_SECONDS:
            raise ValueError("ttl_seconds must be between 1 second and 7 days")
        if not isinstance(reason, str) or len(reason) > 500:
            raise ValueError("reason must contain at most 500 characters")

        with self.engine.begin() as connection:
            now = float(connection.execute(
                text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")
            ).scalar_one())
            try:
                row = connection.execute(text("""
                    INSERT INTO geolink_provider_approvals
                    (task_id,approval_id,approved_by,allowed_providers_json,allowed_models_json,
                     allow_paid_calls,allow_free_calls,status,reason,created_at,expires_at)
                    VALUES (:task,:approval,:by,:providers,:models,:paid,:free,'approved',
                            :reason,:now,:expires)
                    RETURNING *
                """), {
                    "task": task_id,
                    "approval": approval_id,
                    "by": approved_by,
                    "providers": json.dumps(providers, separators=(",", ":")),
                    "models": json.dumps(models, separators=(",", ":")),
                    "paid": allow_paid_calls,
                    "free": allow_free_calls,
                    "reason": reason,
                    "now": now,
                    "expires": now + ttl_seconds,
                }).mappings().one()
            except IntegrityError:
                # Do not leak SQL details or distinguish task/approval ID collisions.
                raise ProviderApprovalConflict("task or approval already has a provider approval") from None
        return self._public_record(row)

    @staticmethod
    def _public_record(row: Any) -> dict[str, Any]:
        item = dict(row)
        item["allowed_providers"] = json.loads(item.pop("allowed_providers_json"))
        item["allowed_models"] = json.loads(item.pop("allowed_models_json"))
        return item

    def resolve_for_task(self, request: Any) -> TrustedProviderApproval | None:
        """Return only an unexpired approval bound to the request's exact task ID."""
        task_id = getattr(request, "task_id", None)
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            return None
        with self.engine.begin() as connection:
            now = float(connection.execute(
                text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")
            ).scalar_one())
            row = connection.execute(text("""
                SELECT * FROM geolink_provider_approvals
                WHERE task_id=:task FOR UPDATE
            """), {"task": task_id}).mappings().first()
            if row is None or row["status"] != "approved":
                return None
            if float(row["expires_at"]) <= now:
                connection.execute(text("""
                    UPDATE geolink_provider_approvals SET status='expired'
                    WHERE task_id=:task AND status='approved'
                """), {"task": task_id})
                return None
            return TrustedProviderApproval(
                approval_id=row["approval_id"],
                task_id=row["task_id"],
                approved_by=row["approved_by"],
                allowed_providers=frozenset(json.loads(row["allowed_providers_json"])),
                allow_paid_calls=bool(row["allow_paid_calls"]),
                allowed_models=frozenset(json.loads(row["allowed_models_json"])),
                allow_free_calls=bool(row["allow_free_calls"]),
            )

    def revoke(self, approval_id: str, *, revoked_by: str, reason: str = "") -> bool:
        """Revoke an approval through a trusted administrative caller."""
        approval_id = self._identifier(approval_id, "approval_id")
        revoked_by = self._identifier(revoked_by, "revoked_by")
        if not isinstance(reason, str) or len(reason) > 500:
            raise ValueError("reason must contain at most 500 characters")
        with self.engine.begin() as connection:
            now = float(connection.execute(
                text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")
            ).scalar_one())
            result = connection.execute(text("""
                UPDATE geolink_provider_approvals
                SET status='revoked', revoked_at=:now, revoked_by=:by, reason=:reason
                WHERE approval_id=:approval AND status='approved'
            """), {"now": now, "by": revoked_by, "reason": reason,
                   "approval": approval_id})
            return result.rowcount == 1

    def list_unusable_task_ids(self, *, limit: int = 500) -> list[str]:
        """Return task IDs whose approvals are revoked or expired for queue cleanup."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5000:
            raise ValueError("limit must be an integer between 1 and 5000")
        with self.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT task_id FROM geolink_provider_approvals
                WHERE status IN ('revoked','expired')
                   OR (status = 'approved' AND expires_at <= EXTRACT(EPOCH FROM clock_timestamp()))
                ORDER BY expires_at ASC
                LIMIT :limit
            """), {"limit": limit}).mappings().all()
        return [str(row["task_id"]) for row in rows]

    def get_by_approval_id(self, approval_id: str) -> dict[str, Any] | None:
        """Look up an approval record by its immutable audit identifier."""
        approval_id = self._identifier(approval_id, "approval_id")
        with self.engine.connect() as conn:
            row = conn.execute(text("""
                SELECT * FROM geolink_provider_approvals
                WHERE approval_id = :approval_id
                LIMIT 1
            """), {"approval_id": approval_id}).mappings().first()
        return self._public_record(row) if row is not None else None

    def get_for_task(self, task_id: str) -> dict[str, Any] | None:
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise ValueError("task_id must be a valid identifier of at most 128 characters")
        with self.engine.begin() as connection:
            row = connection.execute(text("""
                SELECT * FROM geolink_provider_approvals WHERE task_id=:task
            """), {"task": task_id}).mappings().first()
        return self._public_record(row) if row is not None else None

    def close(self) -> None:
        if self._owns_engine:
            self.engine.dispose()
