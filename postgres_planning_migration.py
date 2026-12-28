"""Idempotent migration of SQLite queue and planning metadata to PostgreSQL.

The source SQLite files are read-only. Existing running jobs are requeued with their
old lease tokens invalidated so a worker from the old queue cannot complete them.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from postgres_planning_store import initialize_postgres_planning_schema
from postgres_task_queue import PostgreSQLTaskQueue


_QUEUE_COLUMNS = (
    "id", "task_type", "payload_json", "status", "attempts", "max_attempts",
    "available_at", "lease_owner", "lease_until", "lease_token", "result_json",
    "last_error", "idempotency_key", "created_at", "updated_at",
)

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


def _read_queue_jobs(path: str) -> list[dict[str, Any]]:
    source = sqlite3.connect(path)
    source.row_factory = sqlite3.Row
    try:
        exists = source.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='geolink_jobs'"
        ).fetchone()
        if exists is None:
            return []
        present = {
            row["name"] for row in source.execute("PRAGMA table_info(geolink_jobs)").fetchall()
        }
        selected = [column for column in _QUEUE_COLUMNS if column in present]
        rows = []
        for raw in source.execute(f"SELECT {', '.join(selected)} FROM geolink_jobs").fetchall():
            job = dict(raw)
            job.setdefault("lease_token", None)
            try:
                payload = json.loads(job["payload_json"])
                if not isinstance(payload, dict):
                    raise ValueError
                if job["result_json"] is not None:
                    json.loads(job["result_json"])
            except (TypeError, ValueError, json.JSONDecodeError):
                raise ValueError("source queue contains invalid JSON payload/result") from None
            if len(job["payload_json"].encode("utf-8")) > 256 * 1024:
                raise ValueError("source queue contains a payload larger than PostgreSQL queue limit")
            if job["status"] not in {"queued", "running", "completed", "failed"}:
                raise ValueError("source queue contains an unsupported job status")
            # Never carry a live SQLite lease into the new backend.
            job["lease_owner"] = None
            job["lease_until"] = None
            job["lease_token"] = None
            if job["status"] in {"queued", "running"}:
                if int(job["attempts"]) >= int(job["max_attempts"]):
                    job["status"] = "failed"
                    job["last_error"] = "migration stopped an exhausted SQLite job"
                elif raw["status"] == "running":
                    job["status"] = "queued"
                    job["last_error"] = "requeued during SQLite-to-PostgreSQL migration"
            rows.append(job)
        return rows
    finally:
        source.close()


def migrate_sqlite_planning_to_postgres(
    source_path: str, target_database_url: str, *, source_queue_path: str | None = None,
) -> dict[str, int]:
    """Migrate planning state and, optionally, its SQLite queue in one PG transaction.

    If plan-job mappings exist, their referenced jobs must already exist in the target
    PostgreSQL queue or be included via source_queue_path. Re-running is safe when rows
    are identical; conflicting target rows abort the transaction.
    """
    if not isinstance(source_path, str) or not source_path.strip() or source_path == ":memory:":
        raise ValueError("source_path must identify an existing SQLite database file")
    if not Path(source_path).is_file():
        raise FileNotFoundError("source SQLite planning database does not exist")
    if source_queue_path is None:
        source_queue_path = source_path
    if not isinstance(source_queue_path, str) or not source_queue_path.strip():
        raise ValueError("source_queue_path must identify an SQLite database file")
    if not Path(source_queue_path).is_file():
        raise FileNotFoundError("source SQLite queue database does not exist")
    if not isinstance(target_database_url, str) or not target_database_url.startswith(
        ("postgresql://", "postgresql+psycopg://", "postgres://")
    ):
        raise ValueError("target_database_url must be a PostgreSQL URL")

    normalized = target_database_url.replace("postgres://", "postgresql+psycopg://", 1)
    normalized = normalized.replace("postgresql://", "postgresql+psycopg://", 1)
    queue = PostgreSQLTaskQueue(normalized, initialize=True)
    engine = queue.engine
    counts = {"geolink_jobs": 0, **{table: 0 for table, _, _ in _TABLES}}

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
                table: [dict(row) for row in source.execute(
                    f"SELECT {', '.join(columns)} FROM {table}"
                ).fetchall()]
                for table, _, columns in _TABLES
            }
        finally:
            source.close()

        queue_jobs = _read_queue_jobs(source_queue_path)
        with engine.begin() as connection:
            if queue_jobs:
                col_sql = ", ".join(_QUEUE_COLUMNS)
                bind_sql = ", ".join(f":{column}" for column in _QUEUE_COLUMNS)
                insert_job = text(
                    f"INSERT INTO geolink_jobs ({col_sql}) VALUES ({bind_sql}) ON CONFLICT DO NOTHING"
                )
                select_job = text(
                    f"SELECT {col_sql} FROM geolink_jobs WHERE id=:id"
                )
                for job in queue_jobs:
                    connection.execute(insert_job, job)
                    existing = connection.execute(select_job, job).mappings().first()
                    if existing is None or not _equal_row(existing, job, _QUEUE_COLUMNS):
                        raise ValueError("conflicting target row detected while migrating geolink_jobs")
                    counts["geolink_jobs"] += 1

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

            # A planning mapping must never point to a missing queue job.
            for mapping in snapshots["geolink_plan_jobs"]:
                present = connection.execute(
                    text("SELECT 1 FROM geolink_jobs WHERE id=:job_id"),
                    {"job_id": mapping["job_id"]},
                ).first()
                if present is None:
                    raise ValueError("planning job mapping references a job missing from target PostgreSQL queue")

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
        queue.close()
