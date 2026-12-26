"""Apply the explicit PostgreSQL institutional-continuity schema migration."""
from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import create_engine, text


def apply_migration(database_url: str) -> None:
    if not isinstance(database_url, str) or not database_url.startswith((
        "postgresql://", "postgresql+psycopg://", "postgres://"
    )):
        raise ValueError("A PostgreSQL GEOLINK_DATABASE_URL is required")
    normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1)
    normalized = normalized.replace("postgresql://", "postgresql+psycopg://", 1)
    migration_path = Path(__file__).resolve().parents[1] / "migrations" / "20261226_institutional_continuity.sql"
    sql = migration_path.read_text(encoding="utf-8")
    statements = [part.strip() for part in sql.split(";") if part.strip()]
    engine = create_engine(normalized, pool_pre_ping=True, future=True)
    try:
        with engine.begin() as connection:
            for statement in statements:
                connection.execute(text(statement))
    finally:
        engine.dispose()


if __name__ == "__main__":
    url = os.environ.get("GEOLINK_DATABASE_URL", "").strip()
    apply_migration(url)
    print("Institutional continuity migration applied.")
