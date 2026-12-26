"""Apply the PostgreSQL tool idempotency migration explicitly."""
from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import create_engine, text


def apply_migration(database_url: str) -> None:
    if not isinstance(database_url, str) or not database_url.startswith((
        "postgresql://", "postgresql+psycopg://", "postgres://"
    )):
        raise ValueError("a PostgreSQL GEOLINK_DATABASE_URL is required")
    normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1)
    normalized = normalized.replace("postgresql://", "postgresql+psycopg://", 1)
    migration = Path(__file__).resolve().parents[1] / "migrations" / "20261226_tool_idempotency.sql"
    statements = [part.strip() for part in migration.read_text(encoding="utf-8").split(";") if part.strip()]
    engine = create_engine(normalized, pool_pre_ping=True, future=True)
    try:
        with engine.begin() as connection:
            for statement in statements:
                connection.execute(text(statement))
    finally:
        engine.dispose()


if __name__ == "__main__":
    apply_migration(os.environ.get("GEOLINK_DATABASE_URL", "").strip())
    print("Tool idempotency migration applied.")
