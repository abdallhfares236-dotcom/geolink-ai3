"""Select PostgreSQL shared or durable SQLite institutional continuity."""
from __future__ import annotations

import os
from typing import Any, Mapping

from institutional_continuity import InstitutionalContinuity


def create_institutional_continuity(environ: Mapping[str, str] | None = None) -> Any:
    env = os.environ if environ is None else environ
    backend = str(env.get("GEOLINK_CONTINUITY_BACKEND", "sqlite")).strip().lower()
    database_url = str(env.get("GEOLINK_DATABASE_URL", "")).strip()
    if backend not in {"auto", "sqlite", "postgresql"}:
        raise ValueError("GEOLINK_CONTINUITY_BACKEND must be auto, sqlite, or postgresql")
    is_postgres = database_url.startswith((
        "postgresql://", "postgresql+psycopg://", "postgres://"
    ))
    if backend == "auto" and database_url and not is_postgres:
        raise ValueError("GEOLINK_DATABASE_URL must be a supported PostgreSQL URL for institutional continuity")
    use_postgres = backend == "postgresql" or (backend == "auto" and is_postgres)
    if use_postgres:
        if not is_postgres:
            raise RuntimeError("PostgreSQL continuity requires GEOLINK_DATABASE_URL")
        from postgres_institutional_continuity import PostgreSQLInstitutionalContinuity
        return PostgreSQLInstitutionalContinuity(database_url)
    if backend == "postgresql":
        raise RuntimeError("PostgreSQL continuity requires GEOLINK_DATABASE_URL")
    path = str(env.get(
        "GEOLINK_CONTINUITY_DB", "state/institutional_continuity.sqlite3"
    )).strip()
    if not path or path == ":memory:":
        raise ValueError("GEOLINK_CONTINUITY_DB must be a durable file path")
    return InstitutionalContinuity(path)
