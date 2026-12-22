import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from postgres_worker_presence import PostgreSQLWorkerPresenceStore
from task_queue import SQLiteTaskQueue
from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry
from worker_service import WorkerService, build_default_service


class FakeResult:
    def __init__(self, *, row=None, rowcount=1):
        self.row = row or {"last_seen_at": 100.0, "lease_expires_at": 190.0}
        self.rowcount = rowcount

    def mappings(self):
        return self

    def one(self):
        return self.row


class FakeConnection:
    def __init__(self):
        self.statements = []

    def execute(self, statement, params=None):
        self.statements.append((str(statement), params or {}))
        return FakeResult()


class FakeEngine:
    def __init__(self):
        self.connection = FakeConnection()
        self.disposed = False

    def begin(self):
        return self

    def __enter__(self):
        return self.connection

    def __exit__(self, *args):
        return False

    def dispose(self):
        self.disposed = True


class FakePresenceStore:
    def __init__(self, fail=False):
        self.heartbeats = []
        self.offline = []
        self.fail = fail

    def heartbeat(self, **kwargs):
        if self.fail:
            raise RuntimeError("presence schema unavailable")
        self.heartbeats.append(kwargs)

    def mark_offline(self, instance_id):
        self.offline.append(instance_id)
        return True

    def close(self):
        pass


def identity():
    return {
        "worker_id": "presence-test-worker",
        "hostname": "ci-host",
        "role": "general",
        "model_provider": "mock",
        "task_types": ("ai.task",),
        "capabilities": ("durable-queue",),
    }


def make_service(tmp_path, store):
    queue = SQLiteTaskQueue(str(tmp_path / "presence-jobs.sqlite3"))
    registry = WorkerRegistry()
    definition = WorkerDefinition(
        worker_id="presence-test-worker",
        name="Presence test worker",
        role="general",
        task_types=("ai.task",),
        capabilities=("durable-queue",),
        model_provider="mock",
    )
    registry.register(definition, lambda payload, context: {"ok": True})
    return WorkerService(
        WorkerDispatcher(queue, registry),
        "presence-test-worker",
        idle_poll_seconds=0.02,
        presence_store=store,
        presence_identity=identity(),
        presence_interval_seconds=0.05,
        presence_lease_seconds=15,
    )


def test_presence_store_uses_server_time_and_fenced_instance_upsert():
    engine = FakeEngine()
    store = PostgreSQLWorkerPresenceStore(
        "postgresql+psycopg://user:pass@localhost/geolink",
        engine=engine,
    )
    instance_id = str(uuid4())
    result = store.heartbeat(
        instance_id=instance_id,
        worker_id="worker-1",
        hostname="host-1",
        role="general",
        model_provider="mock",
        task_types=("ai.task",),
        capabilities=("durable-queue",),
        lease_seconds=90,
    )
    assert result == {"last_seen_at": 100.0, "lease_expires_at": 190.0}
    sql, params = engine.connection.statements[1]
    assert "ON CONFLICT (instance_id) DO UPDATE" in sql
    assert "SET LOCAL statement_timeout" in engine.connection.statements[0][0]
    assert "clock_timestamp()" in sql
    assert params["instance_id"] == instance_id
    assert params["lease_seconds"] == 90
    assert store.mark_offline(instance_id) is True
    assert "status='offline'" in engine.connection.statements[3][0]


def test_presence_store_rejects_invalid_lease_and_identity_before_database_use():
    engine = FakeEngine()
    store = PostgreSQLWorkerPresenceStore(
        "postgresql+psycopg://user:pass@localhost/geolink",
        engine=engine,
    )
    with pytest.raises(ValueError):
        store.heartbeat(
            instance_id=str(uuid4()), worker_id="worker-1", hostname="host",
            role="general", model_provider="mock", task_types=(), capabilities=(),
            lease_seconds=1,
        )
    with pytest.raises(ValueError):
        store.mark_offline("../invalid")
    assert engine.connection.statements == []


def test_worker_service_heartbeats_while_idle_and_marks_instance_offline(tmp_path):
    store = FakePresenceStore()
    service = make_service(tmp_path, store)
    try:
        stats = service.run_forever(max_runtime_seconds=1)
        assert stats["stop_reason"] == "max_runtime"
        assert len(store.heartbeats) >= 2
        instance_id = store.heartbeats[0]["instance_id"]
        assert all(item["instance_id"] == instance_id for item in store.heartbeats)
        assert store.offline == [instance_id]
    finally:
        service.close()


def test_worker_service_fails_closed_when_initial_presence_heartbeat_fails(tmp_path):
    store = FakePresenceStore(fail=True)
    service = make_service(tmp_path, store)
    try:
        with pytest.raises(RuntimeError, match="presence schema unavailable"):
            service.run_forever(max_runtime_seconds=1)
        assert store.heartbeats == []
        assert store.offline == []
    finally:
        service.close()


def test_presence_cannot_be_enabled_with_sqlite_queue(monkeypatch):
    monkeypatch.setenv("GEOLINK_WORKER_PRESENCE_ENABLED", "true")
    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "sqlite")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "none")
    with pytest.raises(ValueError, match="PostgreSQL queue"):
        build_default_service()


@pytest.mark.skipif(not os.getenv("GEOLINK_TEST_POSTGRES_URL"), reason="PostgreSQL integration URL is not configured")
def test_postgres_presence_migration_heartbeat_and_offline_transition():
    database_url = os.environ["GEOLINK_TEST_POSTGRES_URL"]
    engine = create_engine(database_url, future=True)
    migration = Path("migrations/20261222_worker_presence.sql").read_text(encoding="utf-8")
    migration = migration.replace("BEGIN;", "").replace("COMMIT;", "")
    statements = [
        item.strip() for item in migration.split(";")
        if item.strip() and item.strip().upper() not in {"BEGIN", "COMMIT"}
    ]
    try:
        with engine.begin() as connection:
            for statement in statements:
                connection.exec_driver_sql(statement)
        store = PostgreSQLWorkerPresenceStore(database_url, engine=engine)
        instance_id = str(uuid4())
        heartbeat = store.heartbeat(
            instance_id=instance_id,
            worker_id="ci-presence-worker",
            hostname="github-actions",
            role="general",
            model_provider="mock",
            task_types=("ai.task",),
            capabilities=("durable-queue",),
            lease_seconds=90,
        )
        assert heartbeat["lease_expires_at"] > heartbeat["last_seen_at"]
        assert store.mark_offline(instance_id) is True
        with engine.connect() as connection:
            row = connection.execute(
                text("SELECT status, lease_expires_at FROM geolink_worker_presence WHERE instance_id=:id"),
                {"id": instance_id},
            ).one()
            assert row.status == "offline"
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM geolink_worker_presence WHERE instance_id=:id"),
                {"id": instance_id},
            )
    finally:
        engine.dispose()


def test_invalid_presence_tuning_is_ignored_when_presence_is_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("GEOLINK_WORKER_PRESENCE_ENABLED", "false")
    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "sqlite")
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "none")
    monkeypatch.setenv("GEOLINK_WORKER_HEARTBEAT_INTERVAL_SECONDS", "not-a-number")
    monkeypatch.setenv("GEOLINK_WORKER_PRESENCE_LEASE_SECONDS", "not-an-integer")
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "jobs.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "usage.sqlite3"))
    service = build_default_service()
    service.close()


def test_lost_heartbeat_stops_new_worker_polls_and_marks_offline(tmp_path):
    class FailingAfterFirstHeartbeat(FakePresenceStore):
        def heartbeat(self, **kwargs):
            if self.heartbeats:
                raise RuntimeError("heartbeat renewal failed")
            self.heartbeats.append(kwargs)

    store = FailingAfterFirstHeartbeat()
    service = make_service(tmp_path, store)
    try:
        stats = service.run_forever(max_runtime_seconds=2)
        assert stats["stop_reason"] == "presence_error"
        assert stats["presence_error_type"] == "RuntimeError"
        assert store.offline == [store.heartbeats[0]["instance_id"]]
    finally:
        service.close()
