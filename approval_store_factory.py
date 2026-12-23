"""Environment-selected durable approval service for GeoLink runtimes.

SQLite remains the local default. PostgreSQL is explicit and fails closed when
its shared database URL is absent; production schema is provisioned by migration.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any, Callable

from approval_service import AuthenticatedApprovalService
from approval_store import ApprovalStore
from postgres_approval_store import PostgreSQLApprovalStore


def create_approval_service_from_environment(
    *,
    environ: Mapping[str, str] | None = None,
    sqlite_path: str | None = None,
    principal_provider: Callable[[], Mapping[str, Any]] | None = None,
) -> AuthenticatedApprovalService:
    """Create the configured approval backend without silently downgrading."""
    env = os.environ if environ is None else environ
    backend = str(env.get("GEOLINK_APPROVAL_BACKEND", "sqlite")).strip().lower()
    if backend == "sqlite":
        path = sqlite_path or str(env.get("GEOLINK_APPROVAL_SQLITE_PATH", "workspace_data/approvals.sqlite3")).strip()
        if not path:
            raise ValueError("GEOLINK_APPROVAL_SQLITE_PATH must be a non-empty path")
        store = ApprovalStore(path)
    elif backend == "postgresql":
        database_url = str(env.get("GEOLINK_DATABASE_URL", "")).strip()
        if not database_url:
            raise ValueError("GEOLINK_DATABASE_URL is required for PostgreSQL approval mode")
        if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
            raise ValueError("GEOLINK_DATABASE_URL must be a PostgreSQL connection URL")
        store = PostgreSQLApprovalStore(database_url)
    else:
        raise ValueError("GEOLINK_APPROVAL_BACKEND must be sqlite or postgresql")
    return AuthenticatedApprovalService(store, principal_provider=principal_provider)
