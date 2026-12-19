from approval_store import ApprovalStore
from agent_engine import GeoLinkAgentEngine
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


class NeverGateway:
    MODE_PROFILES = {"متكيف": {}}


def make_engine(tmp_path, actor_id="geolink-agent-chat-1"):
    calls = []

    def sensitive_write(value: str):
        calls.append(value)
        return {"written": value}

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="demo.sensitive_write",
            description="A test-only sensitive write",
            input_schema={
                "type": "object",
                "properties": {"value": {"type": "string", "maxLength": 40}},
                "required": ["value"],
                "additionalProperties": False,
            },
            permission="propose_change",
            requires_approval=True,
        ),
        handler=sensitive_write,
    )
    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    runtime = ToolExecutionEngine(registry, mode="live", approval_store=store)
    engine = GeoLinkAgentEngine(
        gateway=NeverGateway(),
        tools=[sensitive_write],
        tool_execution_engine=runtime,
        tool_actor_id=actor_id,
    )
    return engine, store, sensitive_write, calls


def invoke(engine, handler, value):
    return engine._execute_tool_call(
        "demo.sensitive_write", {"value": value}, handler, "coder",
    )


def test_agent_creates_one_pending_request_and_never_executes_before_approval(tmp_path):
    engine, store, handler, calls = make_engine(tmp_path)
    first, ok = invoke(engine, handler, "approved-value")
    second, second_ok = invoke(engine, handler, "approved-value")

    assert ok is False and first["status"] == "approval_pending"
    assert second_ok is False and second["approval_request_id"] == first["approval_request_id"]
    assert len(store.list_requests(status="pending")) == 1
    assert calls == []


def test_agent_retries_exact_approved_request_and_consumes_it_once(tmp_path):
    engine, store, handler, calls = make_engine(tmp_path)
    pending, ok = invoke(engine, handler, "approved-value")
    request_id = pending["approval_request_id"]
    assert ok is False

    decision = store.decide(
        request_id, decision="approve", decided_by="trusted-admin",
        decided_role="admin", reason="Reviewed exact arguments",
    )
    assert decision["ok"] is True

    completed, ok = invoke(engine, handler, "approved-value")
    assert ok is True
    assert completed["status"] == "completed"
    assert calls == ["approved-value"]
    assert store.get_request(request_id)["status"] == "consumed"


def test_agent_does_not_reuse_approval_for_changed_arguments(tmp_path):
    engine, store, handler, calls = make_engine(tmp_path)
    pending, _ = invoke(engine, handler, "original")
    store.decide(
        pending["approval_request_id"], decision="approve",
        decided_by="trusted-admin", decided_role="admin",
    )

    changed, ok = invoke(engine, handler, "tampered")
    assert ok is False and changed["status"] == "approval_pending"
    assert changed["approval_request_id"] != pending["approval_request_id"]
    assert calls == []


def test_sensitive_tool_fails_closed_without_agent_actor_identity(tmp_path):
    engine, store, handler, calls = make_engine(tmp_path, actor_id=None)
    result, ok = invoke(engine, handler, "must-not-run")
    assert ok is False
    assert result["status"] == "approval_identity_unavailable"
    assert store.list_requests(status="pending") == []
    assert calls == []


def test_sqlite_approval_lookup_ignores_expired_or_differently_bound_requests(tmp_path):
    engine, store, handler, calls = make_engine(tmp_path)
    pending, _ = invoke(engine, handler, "original")
    definition = store.definition_payload(engine.tool_execution_engine.router.resolve(
        "demo.sensitive_write"
    ).definition)
    lookup = {
        "tool_name": "demo.sensitive_write",
        "actor_role": "coder",
        "actor_id": engine.tool_actor_id,
        "arguments": {"value": "original"},
        "definition": definition,
    }
    assert store.find_pending_request(**lookup) == pending["approval_request_id"]
    assert store.find_pending_request(**{**lookup, "arguments": {"value": "changed"}}) is None
    assert store.find_approved_request(**lookup) is None
    assert calls == []
