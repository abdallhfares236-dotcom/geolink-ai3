import pytest

from tool_audit_store import ToolAuditStore


def test_store_persists_and_redacts_nested_secrets(tmp_path):
    path = str(tmp_path / "audit.sqlite3")
    store = ToolAuditStore(path)
    store.record({
        "timestamp": 10.5,
        "actor_role": "admin",
        "tool": "demo.echo",
        "status": "completed",
        "details": {"api_key": "secret", "nested": {"password": "hidden"}, "ok": True},
    })
    events = ToolAuditStore(path).list_events()
    assert len(events) == 1
    assert events[0]["details"]["api_key"] == "[REDACTED]"
    assert events[0]["details"]["nested"]["password"] == "[REDACTED]"
    assert events[0]["details"]["ok"] is True


@pytest.mark.parametrize("bad_event", [
    {"timestamp": float("nan"), "actor_role": "admin", "tool": "demo.echo", "status": "ok", "details": {}},
    {"timestamp": 1, "actor_role": "admin", "tool": "../shell", "status": "ok", "details": {}},
    {"timestamp": 1, "actor_role": "admin", "tool": "demo.echo", "status": "ok", "details": {"payload": "x" * 20000}},
])
def test_store_rejects_invalid_events(tmp_path, bad_event):
    store = ToolAuditStore(str(tmp_path / "audit.sqlite3"))
    with pytest.raises(ValueError):
        store.record(bad_event)


def test_store_rejects_memory_database(tmp_path):
    with pytest.raises(ValueError):
        ToolAuditStore(":memory:")
