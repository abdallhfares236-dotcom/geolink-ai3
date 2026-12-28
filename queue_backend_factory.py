"""Select the same durable task-queue backend for the UI and worker processes.

SQLite is the default single-host mode. PostgreSQL is selected explicitly and requires
one shared database URL; no silent fallback is allowed when PostgreSQL is requested.
"""
from __future__ import annotations

import os

from queue_backend import QueueBackend
from postgres_task_queue import PostgreSQLTaskQueue
from task_queue import SQLiteTaskQueue


def create_queue_from_environment(*, database_path: str | None = None) -> QueueBackend:
    backend = os.getenv("GEOLINK_QUEUE_BACKEND", "sqlite").strip().lower()
    if backend == "sqlite":
        path = database_path or os.getenv("GEOLINK_DB_PATH", "data/geolink_jobs.sqlite3")
        if not isinstance(path, str) or not path.strip():
            raise ValueError("GEOLINK_DB_PATH must be a non-empty path")
        return SQLiteTaskQueue(path)
    if backend == "postgresql":
        database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
        if not database_url:
            raise ValueError("GEOLINK_DATABASE_URL is required for PostgreSQL queue mode")
        if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
            raise ValueError("GEOLINK_DATABASE_URL must be a PostgreSQL connection URL")
        return PostgreSQLTaskQueue(database_url, initialize=False)
    raise ValueError("GEOLINK_QUEUE_BACKEND must be sqlite or postgresql")
