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


def test_sensitive_tool_rejects_legacy_boolean_approval():
    calls = []
    registry = ToolRegistry()
    registry.register(definition(requires_approval=True), handler=lambda **kwargs: calls.append(kwargs) or "done")
    engine = ToolExecutionEngine(registry, mode="live")
    denied = engine.execute("demo.echo", {"message": "hello"}, approved=True)
    assert denied["status"] == "approval_unavailable"
    assert calls == []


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



def test_durable_approval_binds_identity_arguments_and_definition(tmp_path):
    from approval_store import ApprovalStore

    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    calls = []
    registry = ToolRegistry()
    registry.register(
        definition(requires_approval=True),
        handler=lambda **kwargs: calls.append(kwargs) or {"done": True},
    )
    engine = ToolExecutionEngine(registry, mode="live", approval_store=store)
    requested = engine.request_approval(
        "demo.echo", {"message": "hello"}, actor_role="general",
        requested_by="agent-7",
    )
    assert requested["status"] == "pending"
    assert store.decide(
        requested["request_id"], decision="approve", decided_by="human-1",
        decided_role="admin",
    )["status"] == "approved"

    changed_args = engine.execute(
        "demo.echo", {"message": "changed"}, actor_role="general",
        actor_id="agent-7", approval_request_id=requested["request_id"],
    )
    assert changed_args["status"] == "approval_binding_mismatch"
    assert calls == []

    allowed = engine.execute(
        "demo.echo", {"message": "hello"}, actor_role="general",
        actor_id="agent-7", approval_request_id=requested["request_id"],
    )
    assert allowed["status"] == "completed"
    assert calls == [{"message": "hello"}]
    replay = engine.execute(
        "demo.echo", {"message": "hello"}, actor_role="general",
        actor_id="agent-7", approval_request_id=requested["request_id"],
    )
    assert replay["status"] == "approval_consumed"
    assert len(calls) == 1


def test_approval_requires_admin_and_separation_of_duties(tmp_path):
    from approval_store import ApprovalStore

    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    request = store.create_request(
        tool_name="demo.echo", actor_role="general", requested_by="agent-1",
        arguments={"message": "x"},
        definition={"name": "demo.echo", "version": 1},
    )
    denied_role = store.decide(
        request["request_id"], decision="approve", decided_by="human-2",
        decided_role="general",
    )
    self_approval = store.decide(
        request["request_id"], decision="approve", decided_by="agent-1",
        decided_role="admin",
    )
    assert denied_role["status"] == "denied"
    assert self_approval["status"] == "self_approval_denied"
    assert store.get_request(request["request_id"])["status"] == "pending"


def test_approval_expires_and_cannot_be_consumed(tmp_path):
    from approval_store import ApprovalStore

    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    request = store.create_request(
        tool_name="demo.echo", actor_role="general", requested_by="agent-1",
        arguments={"message": "x"},
        definition={"name": "demo.echo", "version": 1},
        ttl_seconds=5, now=100.0,
    )
    expired = store.decide(
        request["request_id"], decision="approve", decided_by="human-1",
        decided_role="admin", now=105.0,
    )
    assert expired["status"] == "expired"
    assert store.get_request(request["request_id"])["status"] == "expired"


def test_approval_survives_reopen_and_rejects_changed_tool_contract(tmp_path):
    from approval_store import ApprovalStore

    path = str(tmp_path / "approvals.sqlite3")
    store = ApprovalStore(path)
    request = store.create_request(
        tool_name="demo.echo", actor_role="general", requested_by="agent-1",
        arguments={"message": "x"},
        definition={"name": "demo.echo", "version": 1},
    )
    store.decide(
        request["request_id"], decision="approve", decided_by="human-1",
        decided_role="admin",
    )
    reopened = ApprovalStore(path)
    mismatch = reopened.consume(
        request["request_id"], tool_name="demo.echo", actor_role="general",
        actor_id="agent-1", arguments={"message": "x"},
        definition={"name": "demo.echo", "version": 2},
    )
    assert mismatch["status"] == "binding_mismatch"
    valid = reopened.consume(
        request["request_id"], tool_name="demo.echo", actor_role="general",
        actor_id="agent-1", arguments={"message": "x"},
        definition={"name": "demo.echo", "version": 1},
    )
    assert valid["status"] == "consumed"
    assert reopened.consume(
        request["request_id"], tool_name="demo.echo", actor_role="general",
        actor_id="agent-1", arguments={"message": "x"},
        definition={"name": "demo.echo", "version": 1},
    )["status"] == "consumed"


def test_approval_rejects_unknown_and_invalid_ttl(tmp_path):
    from approval_store import ApprovalStore

    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    assert store.decide(
        "unknown-id", decision="approve", decided_by="human-1",
        decided_role="admin",
    )["status"] == "not_found"
    with pytest.raises(ValueError):
        store.create_request(
            tool_name="demo.echo", actor_role="general", requested_by="agent-1",
            arguments={}, definition={}, ttl_seconds=0,
        )


def test_approved_request_expires_before_consumption(tmp_path):
    from approval_store import ApprovalStore

    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    request = store.create_request(
        tool_name="demo.echo", actor_role="general", requested_by="agent-1",
        arguments={"message": "x"},
        definition={"name": "demo.echo", "version": 1},
        ttl_seconds=5, now=100.0,
    )
    assert store.decide(
        request["request_id"], decision="approve", decided_by="human-1",
        decided_role="admin", now=101.0,
    )["status"] == "approved"
    expired = store.consume(
        request["request_id"], tool_name="demo.echo", actor_role="general",
        actor_id="agent-1", arguments={"message": "x"},
        definition={"name": "demo.echo", "version": 1}, now=105.0,
    )
    assert expired["status"] == "expired"
    assert store.get_request(request["request_id"])["status"] == "expired"


def test_legacy_boolean_cannot_bypass_configured_approval_store(tmp_path):
    from approval_store import ApprovalStore

    calls = []
    registry = ToolRegistry()
    registry.register(
        definition(requires_approval=True),
        handler=lambda **kwargs: calls.append(kwargs) or "done",
    )
    engine = ToolExecutionEngine(
        registry, mode="live",
        approval_store=ApprovalStore(str(tmp_path / "approvals.sqlite3")),
    )
    result = engine.execute(
        "demo.echo", {"message": "hello"}, approved=True, actor_id="agent-1",
    )
    assert result["status"] == "approval_pending"
    assert result["approval_request_id"]
    assert calls == []



def test_live_sensitive_call_creates_one_pending_request_then_retries_after_approval(tmp_path):
    from approval_store import ApprovalStore

    calls = []
    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    registry = ToolRegistry()
    registry.register(
        definition(requires_approval=True),
        handler=lambda **kwargs: calls.append(kwargs) or {"done": True},
    )
    engine = ToolExecutionEngine(registry, mode="live", approval_store=store)

    first = engine.execute("demo.echo", {"message": "hello"}, actor_role="general", actor_id="agent-7")
    second = engine.execute("demo.echo", {"message": "hello"}, actor_role="general", actor_id="agent-7")
    assert first["status"] == "approval_pending"
    assert second["status"] == "approval_pending"
    assert second["approval_request_id"] == first["approval_request_id"]
    assert first["created"] is True
    assert second["created"] is False
    assert calls == []

    assert store.decide(
        first["approval_request_id"], decision="approve",
        decided_by="human-admin", decided_role="admin",
    )["status"] == "approved"
    completed = engine.execute(
        "demo.echo", {"message": "hello"}, actor_role="general", actor_id="agent-7"
    )
    assert completed["status"] == "completed"
    assert calls == [{"message": "hello"}]


def test_sqlite_pending_intent_creation_is_serialized_across_threads(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from approval_store import ApprovalStore

    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    kwargs = {
        "tool_name": "demo.echo", "actor_role": "general", "requested_by": "agent-7",
        "arguments": {"message": "same-intent"},
        "definition": {"name": "demo.echo", "version": 1},
    }
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: store.get_or_create_pending_request(**kwargs), range(16)))
    assert len({item["request_id"] for item in results}) == 1
    assert sum(item["created"] for item in results) == 1
