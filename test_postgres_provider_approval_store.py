"""PostgreSQL-backed task-scoped provider approval tests."""
from __future__ import annotations

import os
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from ai_task_protocol import TaskRequest
from postgres_provider_approval_store import (
    PostgreSQLProviderApprovalStore,
    ProviderApprovalConflict,
)
from postgres_task_queue import PostgreSQLTaskQueue

DATABASE_URL = os.getenv("GEOLINK_TEST_POSTGRES_URL", "").strip()
pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="GEOLINK_TEST_POSTGRES_URL is not configured",
)


def _isolated_database():
    parsed = make_url(DATABASE_URL)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    schema = "geolink_provider_approval_" + uuid.uuid4().hex[:12]
    admin = create_engine(parsed, future=True)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query).render_as_string(hide_password=False)
    return admin, schema, scoped_url


def test_postgres_provider_approval_is_task_scoped_expiring_and_revocable() -> None:
    admin, schema, scoped_url = _isolated_database()
    store = PostgreSQLProviderApprovalStore(scoped_url, initialize=True)
    task_id = "approved-task-" + ("x" * 110)  # exercise the full 128-character task ID contract
    approval_id = "approval-" + uuid.uuid4().hex[:12]
    try:
        with pytest.raises(ValueError, match="only free-only OpenRouter calls"):
            store.grant(
                approval_id="approval-paid-" + uuid.uuid4().hex[:10],
                task_id="paid-task-" + uuid.uuid4().hex[:10],
                approved_by="trusted-admin",
                allowed_providers={"gemini"},
                allowed_models={"gemini-2.5-flash"},
                allow_paid_calls=True,
            )
        with pytest.raises(ValueError, match="explicit free model identifiers"):
            store.grant(
                approval_id="approval-placeholder-" + uuid.uuid4().hex[:8],
                task_id="placeholder-task-" + uuid.uuid4().hex[:8],
                approved_by="trusted-admin",
                allowed_providers={"openrouter"},
                allowed_models={"explicit-model:free"},
                allow_free_calls=True,
            )
        created = store.grant(
            approval_id=approval_id,
            task_id=task_id,
            approved_by="trusted-admin",
            allowed_providers={"openrouter"},
            allowed_models={"openai/gpt-oss-20b:free"},
            allow_free_calls=True,
            ttl_seconds=600,
            reason="explicit free-model test approval",
        )
        assert created["status"] == "approved"
        approval = store.resolve_for_task(SimpleNamespace(task_id=task_id))
        assert approval is not None
        assert approval.task_id == task_id
        assert approval.approval_id == approval_id
        assert approval.allowed_providers == frozenset({"openrouter"})
        assert approval.allowed_models == frozenset({"openai/gpt-oss-20b:free"})
        assert approval.allow_free_calls is True
        assert approval.allow_paid_calls is False
        assert store.get_by_approval_id(approval_id)["task_id"] == task_id
        assert store.resolve_for_task(SimpleNamespace(task_id=task_id + "-other")) is None
        with pytest.raises(ProviderApprovalConflict):
            store.grant(
                approval_id=approval_id + "-duplicate",
                task_id=task_id,
                approved_by="trusted-admin",
                allowed_providers={"openrouter"},
                allowed_models={"openai/gpt-oss-20b:free"},
                allow_free_calls=True,
            )
        assert store.revoke(approval_id, revoked_by="trusted-admin", reason="test revocation")
        assert store.resolve_for_task(SimpleNamespace(task_id=task_id)) is None

        expired_task = "expired-task-" + uuid.uuid4().hex[:12]
        store.grant(
            approval_id="approval-" + uuid.uuid4().hex[:12],
            task_id=expired_task,
            approved_by="trusted-admin",
            allowed_providers={"openrouter"},
            allowed_models={"openai/gpt-oss-20b:free"},
            allow_free_calls=True,
        )
        with store.engine.begin() as connection:
            connection.execute(
                text("UPDATE geolink_provider_approvals SET expires_at=0 WHERE task_id=:task"),
                {"task": expired_task},
            )
        assert store.resolve_for_task(SimpleNamespace(task_id=expired_task)) is None
        assert store.get_for_task(expired_task)["status"] == "expired"
        unusable = set(store.list_unusable_task_ids())
        assert expired_task in unusable
        assert task_id in unusable
    finally:
        store.close()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def test_worker_service_routes_only_approved_free_model_via_postgres_store(
    tmp_path, monkeypatch
) -> None:
    admin, schema, scoped_url = _isolated_database()
    store = PostgreSQLProviderApprovalStore(scoped_url, initialize=True)
    service = None
    task_id = "worker-approved-" + uuid.uuid4().hex[:12]

    class FakeGateway:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "ok": True,
                "text": "approved free-model task completed",
                "provider": "openrouter",
                "model": kwargs["model_name"],
                "is_mock": False,
            }

    gateway = FakeGateway()
    try:
        store.grant(
            approval_id="approval-" + uuid.uuid4().hex[:12],
            task_id=task_id,
            approved_by="trusted-admin",
            allowed_providers={"openrouter"},
            allowed_models={"openai/gpt-oss-20b:free"},
            allow_free_calls=True,
            ttl_seconds=600,
            reason="integration test",
        )
        revoked_task_id = "worker-revoked-" + uuid.uuid4().hex[:10]
        revoked_approval = store.grant(
            approval_id="approval-" + uuid.uuid4().hex[:12],
            task_id=revoked_task_id,
            approved_by="trusted-admin",
            allowed_providers={"openrouter"},
            allowed_models={"openai/gpt-oss-20b:free"},
            allow_free_calls=True,
            ttl_seconds=600,
            reason="revocation integration test",
        )
        assert store.revoke(
            revoked_approval["approval_id"],
            revoked_by="trusted-admin",
            reason="must not execute after revocation",
        )
        wrong_model_task_id = "worker-model-denied-" + uuid.uuid4().hex[:10]
        store.grant(
            approval_id="approval-" + uuid.uuid4().hex[:12],
            task_id=wrong_model_task_id,
            approved_by="trusted-admin",
            allowed_providers={"openrouter"},
            allowed_models={"openai/gpt-oss-20b:free"},
            allow_free_calls=True,
            ttl_seconds=600,
            reason="exact model allowlist integration test",
        )
        import worker_service

        monkeypatch.setattr(worker_service, "ModelGateway", lambda: gateway)
        monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "postgresql")
        monkeypatch.setenv("GEOLINK_DATABASE_URL", scoped_url)
        monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "openrouter")
        monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "postgresql")
        monkeypatch.setenv("GEOLINK_ALLOW_FREE_CALLS", "false")
        monkeypatch.setenv("GEOLINK_ALLOW_PAID_CALLS", "false")
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-only-configured-credential")
        monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "usage.sqlite3"))

        expired_task_id = "worker-expired-" + uuid.uuid4().hex[:10]
        expired_approval = store.grant(
            approval_id="approval-" + uuid.uuid4().hex[:12],
            task_id=expired_task_id,
            approved_by="trusted-admin",
            allowed_providers={"openrouter"},
            allowed_models={"openai/gpt-oss-20b:free"},
            allow_free_calls=True,
            ttl_seconds=600,
            reason="startup cleanup integration test",
        )
        prequeue = PostgreSQLTaskQueue(scoped_url, initialize=True)
        try:
            prequeue.enqueue(
                "ai.task",
                {"task_request": TaskRequest(
                    task_id=expired_task_id,
                    task_type="ai.task",
                    objective="Expired approval must not be claimed",
                    preferred_provider="openrouter",
                    model_name="openai/gpt-oss-20b:free",
                    idempotency_key="idempotency-" + expired_task_id,
                ).to_dict()},
                idempotency_key="idempotency-" + expired_task_id,
            )
            prequeue.promote_task_for_provider_approval(
                expired_task_id, provider="openrouter", model_name="openai/gpt-oss-20b:free"
            )
        finally:
            prequeue.close()
        with store.engine.begin() as connection:
            connection.execute(
                text("UPDATE geolink_provider_approvals SET expires_at=0 WHERE approval_id=:approval"),
                {"approval": expired_approval["approval_id"]},
            )

        service = worker_service.build_default_service()
        request = TaskRequest(
            task_id=task_id,
            task_type="ai.task",
            objective="Run one explicitly approved free-model task",
            preferred_provider="openrouter",
            model_name="openai/gpt-oss-20b:free",
            idempotency_key="idempotency-" + task_id,
        )
        service.dispatcher.queue.enqueue(
            "ai.task",
            {"task_request": request.to_dict()},
            idempotency_key=request.idempotency_key,
        )
        service.dispatcher.queue.promote_task_for_provider_approval(
            task_id, provider="openrouter", model_name="openai/gpt-oss-20b:free"
        )
        revoked_request = TaskRequest(
            task_id=revoked_task_id,
            task_type="ai.task",
            objective="This task was revoked and must not reach the model gateway",
            preferred_provider="openrouter",
            model_name="openai/gpt-oss-20b:free",
            idempotency_key="idempotency-" + revoked_task_id,
        )
        wrong_model_request = TaskRequest(
            task_id=wrong_model_task_id,
            task_type="ai.task",
            objective="This task requests a model outside its approved allowlist",
            preferred_provider="openrouter",
            model_name="meta-llama/llama-3.3-70b-instruct:free",
            idempotency_key="idempotency-" + wrong_model_task_id,
        )
        for candidate in (revoked_request, wrong_model_request):
            service.dispatcher.queue.enqueue(
                "ai.task",
                {"task_request": candidate.to_dict()},
                idempotency_key=candidate.idempotency_key,
            )



        stats = service.run_forever(max_tasks=1)
        assert stats["jobs_completed"] == 1
        assert stats["jobs_failed"] == 0
        assert service.dispatcher.queue.get_by_task_id(revoked_task_id)["task_type"] == "ai.task"
        assert service.dispatcher.queue.get_by_task_id(wrong_model_task_id)["task_type"] == "ai.task"
        assert service.dispatcher.queue.get_by_task_id(expired_task_id)["task_type"] == "ai.task"
        assert len(gateway.calls) == 1
        assert gateway.calls[0]["provider"] == "openrouter"
        assert gateway.calls[0]["model_name"] == "openai/gpt-oss-20b:free"
    finally:
        if service is not None:
            service.close()
        store.close()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()



def test_provider_approval_bootstrap_migration_is_idempotent_and_creates_safe_schema() -> None:
    from pathlib import Path

    admin, schema, scoped_url = _isolated_database()
    engine = create_engine(scoped_url, future=True)
    migration = Path("migrations/20261231_provider_approvals_bootstrap.sql").read_text(
        encoding="utf-8"
    )
    without_comments = "\\n".join(
        line for line in migration.splitlines()
        if not line.lstrip().startswith("--")
    )
    statements = [
        part.strip()
        for part in without_comments.split(";")
        if part.strip() and part.strip().upper() not in {"BEGIN", "COMMIT"}
    ]
    try:
        for _ in range(2):
            with engine.begin() as connection:
                for statement in statements:
                    connection.execute(text(statement))
        with engine.connect() as connection:
            columns = connection.execute(text("""
                SELECT column_name, data_type, character_maximum_length
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'geolink_provider_approvals'
            """)).mappings().all()
        by_name = {row["column_name"]: row for row in columns}
        assert by_name["task_id"]["data_type"] == "character varying"
        assert by_name["task_id"]["character_maximum_length"] == 128
        assert by_name["revoked_by"]["character_maximum_length"] == 120
        assert {"approval_id", "approved_by", "status", "expires_at"} <= set(by_name)
        # Runtime construction must now be schema-read-only; the migration owns DDL.
        store = PostgreSQLProviderApprovalStore(scoped_url)
        store.close()
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()
