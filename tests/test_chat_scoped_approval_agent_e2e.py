from agent_engine import GeoLinkAgentEngine
from approval_store import ApprovalStore
from chat_actor_identity import chat_actor_id
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


class NeverGateway:
    MODE_PROFILES = {"متكيف": {}}


def _make_agent(tmp_path, chat_id, calls):
    def sensitive_write(value: str):
        calls.append((chat_id, value))
        return {"written": value}

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="demo.chat_scoped_write",
            description="Test-only sensitive write bound to one chat",
            input_schema={
                "type": "object",
                "properties": {"value": {"type": "string", "maxLength": 40}},
                "required": ["value"],
                "additionalProperties": False,
            },
            permission="execute_safe",
            requires_approval=True,
        ),
        handler=sensitive_write,
    )
    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    runtime = ToolExecutionEngine(registry, mode="live", approval_store=store)
    actor_id = chat_actor_id("trusted-oidc-subject", chat_id)
    agent = GeoLinkAgentEngine(
        gateway=NeverGateway(),
        tools=[sensitive_write],
        tool_execution_engine=runtime,
        actor_context_provider=lambda: (
            {"authenticated": True, "subject": actor_id}
            if actor_id else {"authenticated": False}
        ),
    )
    return agent, store, sensitive_write


def _invoke(agent, handler):
    return agent._execute_tool_call(
        tool_name="demo.chat_scoped_write",
        arguments={"value": "same-sensitive-value"},
        actor_role="general",
        legacy_handler=handler,
    )


def test_approval_cannot_cross_chat_but_exact_origin_chat_can_consume_once(tmp_path):
    calls = []
    origin, store, handler = _make_agent(tmp_path, "chat-origin", calls)
    other_chat, _other_store, other_handler = _make_agent(tmp_path, "chat-other", calls)

    pending, ok = _invoke(origin, handler)
    assert ok is False
    assert pending["status"] == "approval_pending"
    request_id = pending["approval_request_id"]
    assert calls == []

    decision = store.decide(
        request_id,
        decision="approve",
        decided_by="trusted-admin",
        decided_role="admin",
        reason="Reviewed exact tool, arguments, actor and chat",
    )
    assert decision["ok"] is True

    cross_chat, cross_chat_ok = _invoke(other_chat, other_handler)
    assert cross_chat_ok is False
    assert cross_chat["status"] == "approval_pending"
    assert cross_chat["approval_request_id"] != request_id
    assert calls == []

    completed, completed_ok = _invoke(origin, handler)
    assert completed_ok is True
    assert completed["status"] == "completed"
    assert calls == [("chat-origin", "same-sensitive-value")]
    assert store.get_request(request_id)["status"] == "consumed"

    replay, replay_ok = _invoke(origin, handler)
    assert replay_ok is False
    assert replay["status"] == "approval_pending"
    assert calls == [("chat-origin", "same-sensitive-value")]
