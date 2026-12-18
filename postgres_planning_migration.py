"""Idempotent, conflict-detecting migration of SQLite planning metadata to PostgreSQL.

This utility copies metadata only. It does not move queue jobs, execute tasks, or
change the source SQLite database. Run it as an explicit offline migration before
switching a control plane to the PostgreSQL backend.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from postgres_planning_store import initialize_postgres_planning_schema


_TABLES = (
    ("geolink_goals",
     ("goal_id",),
     ("goal_id", "objective", "team_id", "active_revision", "created_at", "updated_at")),
    ("geolink_plan_revisions",
     ("goal_id", "revision"),
     ("goal_id", "revision", "run_id", "plan_json", "status", "created_at")),
    ("geolink_plan_jobs",
     ("goal_id", "revision", "step_id"),
     ("goal_id", "revision", "step_id", "job_id", "created_at")),
    ("geolink_plan_completed",
     ("goal_id", "revision", "step_id"),
     ("goal_id", "revision", "step_id", "source_revision")),
    ("geolink_plan_events",
     ("event_id",),
     ("event_id", "goal_id", "revision", "event_type", "detail_json", "created_at")),
)


def _equal_row(existing: Any, source: dict[str, Any], columns: tuple[str, ...]) -> bool:
    return all(existing[column] == source[column] for column in columns)


def migrate_sqlite_planning_to_postgres(
    source_path: str, target_database_url: str,
) -> dict[str, int]:
    """Copy all planning metadata transactionally; safe to rerun if rows are identical."""
    if not isinstance(source_path, str) or not source_path.strip() or source_path == ":memory:":
        raise ValueError("source_path must identify an existing SQLite database file")
    if not Path(source_path).is_file():
        raise FileNotFoundError("source SQLite planning database does not exist")
    if not isinstance(target_database_url, str) or not target_database_url.startswith(
        ("postgresql://", "postgresql+psycopg://", "postgres://")
    ):
        raise ValueError("target_database_url must be a PostgreSQL URL")

    normalized = target_database_url.replace("postgres://", "postgresql+psycopg://", 1)
    normalized = normalized.replace("postgresql://", "postgresql+psycopg://", 1)
    parsed = make_url(normalized)
    engine = create_engine(parsed, pool_pre_ping=True, future=True)
    counts = {table: 0 for table, _, _ in _TABLES}

    try:
        initialize_postgres_planning_schema(engine)
        source = sqlite3.connect(source_path)
        source.row_factory = sqlite3.Row
        try:
            existing_tables = {
                row["name"] for row in source.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            missing = [table for table, _, _ in _TABLES if table not in existing_tables]
            if missing:
                raise ValueError("source SQLite database is missing planning tables: " + ", ".join(missing))
            snapshots = {
                table: [dict(row) for row in source.execute(f"SELECT {', '.join(columns)} FROM {table}").fetchall()]
                for table, _, columns in _TABLES
            }
        finally:
            source.close()

        with engine.begin() as connection:
            for table, primary_key, columns in _TABLES:
                col_sql = ", ".join(columns)
                bind_sql = ", ".join(f":{column}" for column in columns)
                key_where = " AND ".join(f"{column}=:{column}" for column in primary_key)
                insert = text(
                    f"INSERT INTO {table} ({col_sql}) VALUES ({bind_sql}) ON CONFLICT DO NOTHING"
                )
                select = text(f"SELECT {col_sql} FROM {table} WHERE {key_where}")
                for source_row in snapshots[table]:
                    connection.execute(insert, source_row)
                    existing = connection.execute(select, source_row).mappings().first()
                    if existing is None or not _equal_row(existing, source_row, columns):
                        raise ValueError(
                            f"conflicting target row detected while migrating {table}"
                        )
                    counts[table] += 1

            event_max = connection.execute(
                text("SELECT MAX(event_id) FROM geolink_plan_events")
            ).scalar_one()
            if event_max is not None:
                connection.execute(text("""
                    SELECT setval(
                        pg_get_serial_sequence('geolink_plan_events', 'event_id'),
                        :event_max, true
                    )
                """), {"event_max": int(event_max)})
        return counts
    finally:
        engine.dispose()
