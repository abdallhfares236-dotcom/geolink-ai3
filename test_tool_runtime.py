import pytest

from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


SCHEMA = {
    "type": "object",
    "properties": {
        "message": {"type": "string", "maxLength": 40},
        "count": {"type": "integer", "minimum": 1, "maximum": 5},
    },
    "required": ["message"],
    "additionalProperties": False,
}


def definition(**overrides):
    values = {
        "name": "demo.echo",
        "description": "A harmless test tool",
        "input_schema": SCHEMA,
        "permission": "execute_safe",
        "requires_approval": False,
        "idempotent": False,
    }
    values.update(overrides)
    return ToolDefinition(**values)


def test_registration_does_not_execute_handler():
    calls = []
    registry = ToolRegistry()
    registry.register(definition(), handler=lambda **kwargs: calls.append(kwargs))
    assert calls == []
    assert registry.list_tools()[0]["has_handler"] is True


def test_mock_mode_never_invokes_handler():
    calls = []
    registry = ToolRegistry()
    registry.register(definition(), handler=lambda **kwargs: calls.append(kwargs))
    result = ToolExecutionEngine(registry).execute(
        "demo.echo", {"message": "hello"}
    )
    assert result["status"] == "simulated"
    assert calls == []


def test_unknown_tools_are_denied():
    engine = ToolExecutionEngine(ToolRegistry())
    result = engine.execute("system.shell", {})
    assert result["status"] == "denied"


def test_sensitive_tool_requires_explicit_approval():
    registry = ToolRegistry()
    registry.register(definition(requires_approval=True), handler=lambda **kwargs: "done")
    engine = ToolExecutionEngine(registry, mode="live")
    denied = engine.execute("demo.echo", {"message": "hello"})
    assert denied["status"] == "approval_required"
    allowed = engine.execute("demo.echo", {"message": "hello"}, approved=True)
    assert allowed["status"] == "completed"


def test_role_permission_is_enforced():
    registry = ToolRegistry()
    registry.register(definition(permission="approve_sensitive"), handler=lambda **kwargs: "done")
    engine = ToolExecutionEngine(registry, mode="live")
    result = engine.execute("demo.echo", {"message": "hello"}, actor_role="general")
    assert result["status"] == "denied"


@pytest.mark.parametrize(
    "arguments",
    [
        {"count": 2},
        {"message": 42},
        {"message": "hello", "unexpected": True},
        {"message": "x" * 41},
        {"message": "hello", "count": 0},
    ],
)
def test_schema_validation_rejects_invalid_arguments(arguments):
    registry = ToolRegistry()
    registry.register(definition())
    result = ToolExecutionEngine(registry).execute("demo.echo", arguments)
    assert result["status"] == "invalid"


def test_live_execution_and_idempotency_replay():
    calls = []
    registry = ToolRegistry()
    registry.register(
        definition(idempotent=True),
        handler=lambda **kwargs: calls.append(kwargs) or {"echo": kwargs["message"]},
    )
    engine = ToolExecutionEngine(registry, mode="live")
    first = engine.execute(
        "demo.echo", {"message": "hello"}, idempotency_key="request-1"
    )
    second = engine.execute(
        "demo.echo", {"message": "hello"}, idempotency_key="request-1"
    )
    assert first["status"] == "completed"
    assert second == first
    assert len(calls) == 1


def test_redaction_masks_secret_values_in_nested_audit_data():
    redacted = ToolExecutionEngine._redact(
        {
            "api_key": "do-not-log",
            "nested": {"Authorization": "Bearer secret-value"},
            "safe": "visible",
        }
    )
    assert redacted["api_key"] == "[REDACTED]"
    assert redacted["nested"]["Authorization"] == "[REDACTED]"
    assert redacted["safe"] == "visible"


def test_audit_events_do_not_include_raw_arguments():
    registry = ToolRegistry()
    registry.register(definition())
    engine = ToolExecutionEngine(registry)
    engine.execute("demo.echo", {"message": "private-input"})
    assert "private-input" not in str(engine.list_audit_events())


def test_registration_rejects_malformed_property_rules():
    registry = ToolRegistry()
    malformed = {
        "type": "object",
        "properties": {"message": "string"},
        "required": ["message"],
        "additionalProperties": False,
    }
    with pytest.raises(ValueError):
        registry.register(definition(input_schema=malformed))



def test_unknown_role_fails_closed_instead_of_inheriting_general_permissions():
    registry = ToolRegistry()
    registry.register(definition(permission="read"), handler=lambda **kwargs: "secret")
    result = ToolExecutionEngine(registry, mode="live").execute(
        "demo.echo", {"message": "hello"}, actor_role="unknown-role"
    )
    assert result["status"] == "denied"


def test_approval_requires_an_actual_boolean_not_truthy_text():
    calls = []
    registry = ToolRegistry()
    registry.register(definition(requires_approval=True), handler=lambda **kwargs: calls.append(kwargs))
    result = ToolExecutionEngine(registry, mode="live").execute(
        "demo.echo", {"message": "hello"}, approved="yes"
    )
    assert result["status"] == "invalid"
    assert calls == []


def test_empty_idempotency_key_is_rejected_when_supplied():
    registry = ToolRegistry()
    registry.register(definition(idempotent=True), handler=lambda **kwargs: "done")
    result = ToolExecutionEngine(registry, mode="live").execute(
        "demo.echo", {"message": "hello"}, idempotency_key=""
    )
    assert result["status"] == "invalid"


def test_registered_schema_is_defensively_frozen():
    schema = {
        "type": "object",
        "properties": {"message": {"type": "string", "maxLength": 40}},
        "required": ["message"],
        "additionalProperties": False,
    }
    registry = ToolRegistry()
    registry.register(definition(input_schema=schema))
    schema["properties"]["message"]["maxLength"] = 1
    assert registry.get("demo.echo").definition.input_schema["properties"]["message"]["maxLength"] == 40
    with pytest.raises(TypeError):
        registry.get("demo.echo").definition.input_schema["properties"]["message"]["maxLength"] = 1


@pytest.mark.parametrize("result_value", [
    {"value": object()},
    {"value": float("nan")},
    {"value": "x" * (64 * 1024 + 1)},
])
def test_live_tool_results_must_be_finite_json_and_bounded(result_value):
    registry = ToolRegistry()
    registry.register(definition(), handler=lambda **kwargs: result_value)
    result = ToolExecutionEngine(registry, mode="live").execute(
        "demo.echo", {"message": "hello"}
    )
    assert result["status"] == "failed"



def test_live_execution_persists_audit_events_and_reads_them_back(tmp_path):
    from tool_audit_store import ToolAuditStore

    store = ToolAuditStore(str(tmp_path / "audit.sqlite3"))
    registry = ToolRegistry()
    registry.register(definition(), handler=lambda **kwargs: {"echo": kwargs["message"]})
    engine = ToolExecutionEngine(registry, mode="live", audit_store=store)
    result = engine.execute("demo.echo", {"message": "hello"})
    assert result["status"] == "completed"
    assert result["audit_persisted"] is True
    events = store.list_events()
    assert [event["status"] for event in events] == ["completed", "started"]
    assert events[0]["tool"] == "demo.echo"


def test_live_execution_fails_closed_when_durable_audit_cannot_record_start():
    class BrokenAuditStore:
        def record(self, event):
            raise OSError("disk unavailable")

    calls = []
    registry = ToolRegistry()
    registry.register(definition(), handler=lambda **kwargs: calls.append(kwargs) or "done")
    result = ToolExecutionEngine(
        registry, mode="live", audit_store=BrokenAuditStore()
    ).execute("demo.echo", {"message": "hello"})
    assert result["status"] == "audit_unavailable"
    assert calls == []


def test_durable_audit_store_redacts_secrets_and_survives_reopen(tmp_path):
    from tool_audit_store import ToolAuditStore

    path = str(tmp_path / "audit.sqlite3")
    store = ToolAuditStore(path)
    store.record({
        "timestamp": 123.0,
        "actor_role": "admin",
        "tool": "demo.echo",
        "status": "completed",
        "details": {
            "api_key": "must-not-persist",
            "nested": {"authorization": "Bearer private"},
            "safe": "kept",
        },
    })
    reopened = ToolAuditStore(path)
    event = reopened.list_events()[0]
    assert event["details"]["api_key"] == "[REDACTED]"
    assert event["details"]["nested"]["authorization"] == "[REDACTED]"
    assert event["details"]["safe"] == "kept"
    assert "must-not-persist" not in str(event)


def test_durable_audit_store_rejects_invalid_or_oversized_events(tmp_path):
    from tool_audit_store import ToolAuditStore

    store = ToolAuditStore(str(tmp_path / "audit.sqlite3"))
    base = {
        "timestamp": 1.0,
        "actor_role": "admin",
        "tool": "demo.echo",
        "status": "completed",
        "details": {},
    }
    with pytest.raises(ValueError):
        store.record({**base, "timestamp": float("nan")})
    with pytest.raises(ValueError):
        store.record({**base, "details": {"note": "x" * (20 * 1024)}})
