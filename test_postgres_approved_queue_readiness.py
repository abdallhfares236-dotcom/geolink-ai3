"""Real-PostgreSQL contract tests for approved worker queue readiness.

These tests create an isolated schema and never touch a production database.
"""
from __future__ import annotations

import json
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from scripts.check_approved_queue_work import queue_readiness_snapshot


DATABASE_URL = os.getenv("GEOLINK_TEST_POSTGRES_URL", "").strip()
pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="GEOLINK_TEST_POSTGRES_URL is not configured",
)


def test_queue_readiness_requires_exact_live_free_only_approval() -> None:
    parsed = make_url(DATABASE_URL)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    schema = "geolink_queue_ready_" + uuid.uuid4().hex[:12]
    admin = create_engine(parsed, future=True)
    scoped_engine = None
    try:
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        query = dict(parsed.query)
        query["options"] = f"-csearch_path={schema}"
        scoped_url = parsed.set(query=query).render_as_string(hide_password=False)

        scoped_engine = create_engine(scoped_url, future=True)
        with scoped_engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE geolink_jobs (
                    job_id TEXT PRIMARY KEY,
                    task_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    available_at DOUBLE PRECISION NOT NULL,
                    payload_json TEXT NOT NULL
                )
            """))
            connection.execute(text("""
                CREATE TABLE geolink_provider_approvals (
                    task_id VARCHAR(128) PRIMARY KEY,
                    status VARCHAR(16) NOT NULL,
                    expires_at DOUBLE PRECISION NOT NULL,
                    allow_free_calls BOOLEAN NOT NULL,
                    allow_paid_calls BOOLEAN NOT NULL,
                    allowed_providers_json TEXT NOT NULL,
                    allowed_models_json TEXT NOT NULL
                )
            """))

            now = float(connection.execute(
                text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")
            ).scalar_one())

            def add_approval(task_id: str, *, status: str = "approved",
                             expires_at: float | None = None,
                             free: bool = True, paid: bool = False,
                             providers: list[str] | None = None,
                             models: list[str] | None = None) -> None:
                connection.execute(text("""
                    INSERT INTO geolink_provider_approvals
                    (task_id,status,expires_at,allow_free_calls,allow_paid_calls,
                     allowed_providers_json,allowed_models_json)
                    VALUES (:task,:status,:expires,:free,:paid,:providers,:models)
                """), {
                    "task": task_id,
                    "status": status,
                    "expires": expires_at if expires_at is not None else now + 600,
                    "free": free,
                    "paid": paid,
                    "providers": json.dumps(providers or ["openrouter"]),
                    "models": json.dumps(models or ["openai/gpt-oss-20b:free"]),
                })

            def add_job(task_id: str, *, model: str = "openai/gpt-oss-20b:free",
                        available_at: float | None = None) -> None:
                connection.execute(text("""
                    INSERT INTO geolink_jobs
                    (job_id,task_type,status,available_at,payload_json)
                    VALUES (:job,'ai.task.approved.openrouter','queued',:available,:payload)
                """), {
                    "job": "job-" + task_id,
                    "available": available_at if available_at is not None else now - 1,
                    "payload": json.dumps({"task_request": {
                        "task_id": task_id,
                        "model_name": model,
                    }}),
                })

            add_approval("task-valid")
            add_job("task-valid")
            add_job("task-missing-approval")
            add_approval("task-revoked", status="revoked")
            add_job("task-revoked")
            add_approval("task-expired", expires_at=now - 1)
            add_job("task-expired")
            add_approval("task-paid", free=True, paid=True)
            add_job("task-paid")
            add_approval("task-wrong-provider", providers=["gemini"])
            add_job("task-wrong-provider")
            add_approval("task-wrong-model", models=["another/model:free"])
            add_job("task-wrong-model")
            add_approval("task-not-yet-available")
            add_job("task-not-yet-available", available_at=now + 600)

        snapshot = queue_readiness_snapshot(scoped_url)

        assert snapshot["queued_total"] == 8
        assert snapshot["queued_approved_openrouter"] == 2
        assert snapshot["ready_approved_openrouter"] == 1
        assert snapshot["queued_approved_other"] == 6
        assert snapshot["has_ready_approved_openrouter_work"] is True
        assert "task-valid" not in json.dumps(snapshot)
        assert "task-missing-approval" not in json.dumps(snapshot)

        # Repeated scheduler polls are read-only: readiness must remain stable
        # and must not mutate the queue or approval ledger.
        repeated = queue_readiness_snapshot(scoped_url)
        assert repeated == snapshot
        with scoped_engine.connect() as connection:
            assert connection.execute(
                text("SELECT COUNT(*) FROM geolink_jobs")
            ).scalar_one() == 8
            assert connection.execute(
                text("SELECT COUNT(*) FROM geolink_provider_approvals")
            ).scalar_one() == 7

        # Removing the sole currently-ready approval must immediately close the
        # readiness gate, even though the queue row keeps its approved route prefix.
        with scoped_engine.begin() as connection:
            connection.execute(text(
                "DELETE FROM geolink_provider_approvals WHERE task_id='task-valid'"
            ))
        blocked = queue_readiness_snapshot(scoped_url)
        assert blocked["ready_approved_openrouter"] == 0
        assert blocked["has_ready_approved_openrouter_work"] is False
    finally:
        if scoped_engine is not None:
            scoped_engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()
