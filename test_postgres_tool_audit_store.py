"""Contract and PostgreSQL integration tests for shared tool-audit storage."""
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, text

from postgres_tool_audit_store import PostgreSQLToolAuditStore
from tool_audit_backend_factory import create_tool_audit_store
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


def test_postgres_store_contract_and_redaction_with_sqlite_compatible_engine():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = PostgreSQLToolAuditStore("postgresql://unused", engine=engine, initialize_schema=True)
    event_id = store.record({
        "timestamp": 123.5, "actor_role": "general",
        "tool": "safe_echo", "status": "completed",
        "details": {"api_token": "must-not-persist", "nested": {"password": "hidden"}},
    })
    event = store.list_events(10)[0]
    assert event_id
    assert event["tool"] == "safe_echo"
    assert event["details"]["api_token"] == "[REDACTED]"
    assert event["details"]["nested"]["password"] == "[REDACTED]"
    store.close()
    engine.dispose()


def test_postgres_store_rejects_invalid_or_oversized_events():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = PostgreSQLToolAuditStore("postgresql://unused", engine=engine, initialize_schema=True)
    with pytest.raises(ValueError, match="timestamp"):
        store.record({"timestamp": float("nan"), "actor_role": "general",
                      "tool": "safe_echo", "status": "ok"})
    with pytest.raises(ValueError, match="storage limit"):
        store.record({"timestamp": 1, "actor_role": "general", "tool": "safe_echo",
                      "status": "ok", "details": {"data": "x" * 17000}})
    with pytest.raises(ValueError, match="tool name"):
        store.record({"timestamp": 1, "actor_role": "general",
                      "tool": "../shell", "status": "ok"})
    engine.dispose()


def test_audit_factory_selects_postgres_or_sqlite(monkeypatch, tmp_path):
    import postgres_tool_audit_store

    class FakePostgresStore:
        def __init__(self, url):
            self.url = url

    monkeypatch.setattr(postgres_tool_audit_store, "PostgreSQLToolAuditStore", FakePostgresStore)
    shared = create_tool_audit_store({
        "GEOLINK_DATABASE_URL": "postgresql+psycopg://db/geolink",
    })
    assert isinstance(shared, FakePostgresStore)
    assert shared.url == "postgresql+psycopg://db/geolink"

    local = create_tool_audit_store({
        "GEOLINK_AUDIT_DB_PATH": str(tmp_path / "audit.sqlite3"),
    })
    assert local.__class__.__name__ == "ToolAuditStore"


def test_audit_factory_fails_closed_for_explicit_postgres_without_url():
    with pytest.raises(RuntimeError, match="PostgreSQL GEOLINK_DATABASE_URL"):
        create_tool_audit_store({"GEOLINK_AUDIT_BACKEND": "postgresql"})


def test_postgres_audit_store_concurrent_append_and_immutability():
    database_url = os.environ.get("GEOLINK_TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("PostgreSQL integration URL is not configured")
    store = PostgreSQLToolAuditStore(database_url, initialize_schema=True)
    marker = "audit-" + uuid.uuid4().hex

    def write(index):
        return store.record({
            "timestamp": time.time() + index / 1000,
            "actor_role": "general", "tool": "safe_echo", "status": "completed",
            "details": {"run_marker": marker, "index": index, "api_token": "secret"},
        })

    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            event_ids = list(pool.map(write, range(12)))
        assert len(set(event_ids)) == 12
        matches = [
            event for event in store.list_events(500)
            if event["details"].get("run_marker") == marker
        ]
        assert len(matches) == 12
        assert {event["details"]["index"] for event in matches} == set(range(12))
        assert all(event["details"]["api_token"] == "[REDACTED]" for event in matches)

        with store.engine.begin() as connection:
            event_id = connection.execute(text("""
                SELECT event_id FROM geolink_tool_audit_events
                WHERE details_json::jsonb ->> 'run_marker' = :marker LIMIT 1
            """), {"marker": marker}).scalar_one()
        for statement in (
            "UPDATE geolink_tool_audit_events SET status='tampered' WHERE event_id=:id",
            "DELETE FROM geolink_tool_audit_events WHERE event_id=:id",
        ):
            with pytest.raises(Exception, match="append-only"):
                with store.engine.begin() as connection:
                    connection.execute(text(statement), {"id": event_id})
        with pytest.raises(Exception, match="append-only"):
            with store.engine.begin() as connection:
                connection.execute(text("TRUNCATE TABLE geolink_tool_audit_events"))
    finally:
        store.close()


def test_live_tool_execution_uses_postgres_audit_store_contract():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    audit = PostgreSQLToolAuditStore(
        "postgresql://unused", engine=engine, initialize_schema=True
    )
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="demo.echo",
            description="A harmless audit integration test",
            input_schema={
                "type": "object",
                "properties": {"message": {"type": "string", "maxLength": 40}},
                "required": ["message"],
                "additionalProperties": False,
            },
            permission="execute_safe",
        ),
        handler=lambda **kwargs: {"echo": kwargs["message"]},
    )
    runtime = ToolExecutionEngine(registry, mode="live", audit_store=audit)
    result = runtime.execute("demo.echo", {"message": "hello"})
    assert result["status"] == "completed"
    assert result["audit_persisted"] is True
    assert {event["status"] for event in audit.list_events()} == {"started", "completed"}
    assert all(event["tool"] == "demo.echo" for event in audit.list_events())
    engine.dispose()
