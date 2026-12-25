"""Apply the narrowly scoped worker-presence migration with schema-owner checks."""
from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Any

from sqlalchemy import create_engine, text


REQUIRED_COLUMNS = {
    "instance_id", "worker_id", "hostname", "role", "model_provider",
    "task_types_json", "capabilities_json", "status", "started_at",
    "last_seen_at", "lease_expires_at",
}


def parse_migration_statements(sql: str) -> tuple[str, ...]:
    """Parse this simple, reviewed DDL file; reject unexpected transaction wrappers."""
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("worker-presence migration SQL is empty")
    cleaned = "\n".join(
        line for line in sql.splitlines()
        if line.strip() and not line.lstrip().startswith("--")
    )
    statements = tuple(
        part.strip() for part in cleaned.split(";")
        if part.strip() and part.strip().upper() not in {"BEGIN", "COMMIT"}
    )
    if len(statements) != 2:
        raise ValueError("worker-presence migration must contain exactly two DDL statements")
    normalized = " ".join(statements).lower()
    if ("create table if not exists geolink_worker_presence" not in normalized
            or "create index if not exists idx_geolink_worker_presence_lease" not in normalized):
        raise ValueError("worker-presence migration does not match the reviewed table/index contract")
    return statements


def apply_worker_presence_migration(database_url: str, migration_sql: str) -> dict[str, Any]:
    if not isinstance(database_url, str) or not database_url.strip():
        raise ValueError("GEOLINK_DATABASE_URL is required")
    url = database_url.strip()
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    if not url.startswith("postgresql+psycopg://"):
        raise ValueError("worker-presence migration requires PostgreSQL with psycopg")
    statements = parse_migration_statements(migration_sql)
    engine = create_engine(
        url, pool_pre_ping=True, pool_timeout=5,
        connect_args={"connect_timeout": 5}, future=True,
    )
    try:
        with engine.begin() as connection:
            connection.execute(text("SET LOCAL lock_timeout = '5s'"))
            connection.execute(text("SET LOCAL statement_timeout = '15s'"))
            is_owner = connection.execute(text("""
                SELECT EXISTS (
                    SELECT 1
                    FROM pg_namespace AS n
                    JOIN pg_roles AS r ON r.rolname = current_user
                    WHERE n.nspname = current_schema()
                      AND (n.nspowner = r.oid OR r.rolsuper)
                )
            """)).scalar_one()
            if not is_owner:
                raise PermissionError(
                    "connected PostgreSQL role is not the current schema owner or a superuser"
                )
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('geolink-worker-presence-migration'))")
            )
            for statement in statements:
                connection.execute(text(statement))
            rows = connection.execute(text("""
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'geolink_worker_presence'
            """)).scalars().all()
            missing = sorted(REQUIRED_COLUMNS - set(rows))
            index_exists = connection.execute(text("""
                SELECT EXISTS (
                    SELECT 1 FROM pg_indexes
                    WHERE schemaname = current_schema()
                      AND indexname = 'idx_geolink_worker_presence_lease'
                )
            """)).scalar_one()
            if missing or not index_exists:
                raise RuntimeError(
                    "worker-presence migration verification failed: "
                    + (("missing columns " + ",".join(missing)) if missing else "")
                    + (("; " if missing and not index_exists else "")
                       + "lease index missing" if not index_exists else "")
                )
            schema = connection.execute(text("SELECT current_schema()")).scalar_one()
        return {
            "status": "applied_and_verified",
            "schema": str(schema),
            "table": "geolink_worker_presence",
            "required_columns_verified": len(REQUIRED_COLUMNS),
            "lease_index_verified": True,
        }
    finally:
        engine.dispose()


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    migration_path = root / "migrations" / "20261222_worker_presence.sql"
    result = apply_worker_presence_migration(
        os.getenv("GEOLINK_DATABASE_URL", ""),
        migration_path.read_text(encoding="utf-8"),
    )
    import json
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
