"""Select a durable local SQLite or shared PostgreSQL tool-audit backend."""
from __future__ import annotations

import os
from typing import Any, Mapping

from tool_audit_store import ToolAuditStore


def create_tool_audit_store(environ: Mapping[str, str] | None = None) -> Any:
    """Select PostgreSQL from a shared URL, otherwise retain local SQLite."""
    env = os.environ if environ is None else environ
    backend = str(env.get("GEOLINK_AUDIT_BACKEND", "auto")).strip().lower()
    database_url = str(env.get("GEOLINK_DATABASE_URL", "")).strip()
    if backend not in {"auto", "sqlite", "postgresql"}:
        raise ValueError("GEOLINK_AUDIT_BACKEND must be auto, sqlite, or postgresql")

    is_postgres_url = database_url.startswith((
        "postgresql://", "postgresql+psycopg://", "postgres://"
    ))
    use_postgres = backend == "postgresql" or (backend == "auto" and is_postgres_url)
    if use_postgres:
        if not is_postgres_url:
            raise RuntimeError(
                "PostgreSQL audit backend requires a PostgreSQL GEOLINK_DATABASE_URL"
            )
        from postgres_tool_audit_store import PostgreSQLToolAuditStore
        return PostgreSQLToolAuditStore(database_url)

    path = str(env.get(
        "GEOLINK_AUDIT_DB_PATH", "data/geolink_tool_audit.sqlite3"
    )).strip()
    if not path or path == ":memory:":
        raise ValueError("GEOLINK_AUDIT_DB_PATH must be a durable file path")
    return ToolAuditStore(path)
