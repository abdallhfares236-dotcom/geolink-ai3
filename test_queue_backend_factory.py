from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from background_task_service import recent_background_jobs, submit_background_task
from postgres_task_queue import PostgreSQLTaskQueue
from queue_backend_factory import create_queue_from_environment
from task_queue import SQLiteTaskQueue


def test_queue_factory_defaults_to_sqlite_and_ui_can_enqueue(tmp_path, monkeypatch):
    monkeypatch.delenv("GEOLINK_QUEUE_BACKEND", raising=False)
    monkeypatch.delenv("GEOLINK_DATABASE_URL", raising=False)
    queue = create_queue_from_environment(database_path=str(tmp_path / "ui.sqlite3"))
    assert isinstance(queue, SQLiteTaskQueue)

    submitted = submit_background_task(queue, "Prepare a durable project report")
    jobs = recent_background_jobs(queue)
    assert submitted["created"] is True
    assert len(jobs) == 1
    assert jobs[0]["objective"] == "Prepare a durable project report"
    close = getattr(queue, "close", None)
    if callable(close):
        close()


def test_queue_factory_fails_closed_when_postgres_url_is_missing(monkeypatch):
    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "postgresql")
    monkeypatch.delenv("GEOLINK_DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="GEOLINK_DATABASE_URL is required"):
        create_queue_from_environment()


def test_queue_factory_rejects_unknown_backend(monkeypatch):
    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "redis")
    with pytest.raises(ValueError, match="must be sqlite or postgresql"):
        create_queue_from_environment()


@pytest.mark.skipif(
    not os.getenv("GEOLINK_TEST_POSTGRES_URL"),
    reason="GEOLINK_TEST_POSTGRES_URL is not configured",
)
def test_streamlit_background_task_uses_shared_postgres_queue(monkeypatch):
    parsed = make_url(os.environ["GEOLINK_TEST_POSTGRES_URL"])
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    schema = "geolink_ui_queue_" + uuid.uuid4().hex[:12]
    admin = create_engine(parsed, future=True)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query).render_as_string(hide_password=False)
    # Provision only this disposable per-test schema; the queue factory stays read-only.
    schema_queue = PostgreSQLTaskQueue(scoped_url, initialize=True)
    schema_queue.close()
    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "postgresql")
    monkeypatch.setenv("GEOLINK_DATABASE_URL", scoped_url)
    queue = None
    try:
        queue = create_queue_from_environment()
        assert isinstance(queue, PostgreSQLTaskQueue)
        submitted = submit_background_task(queue, "Run a cloud-backed background task")
        jobs = recent_background_jobs(queue)
        assert submitted["created"] is True
        assert len(jobs) == 1
        assert jobs[0]["objective"] == "Run a cloud-backed background task"
        assert jobs[0]["status"] == "queued"
    finally:
        if queue is not None:
            queue.close()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()
