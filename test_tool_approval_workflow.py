from approval_store import ApprovalStore
from agent_engine import GeoLinkAgentEngine
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


class NeverGateway:
    MODE_PROFILES = {"متكيف": {}}


def make_runtime(tmp_path):
    calls = []
    def dangerous_write(value: str):
        calls.append(value)
        return {"written": value}
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="demo.write", description="Sensitive test write",
            input_schema={
                "type": "object",
                "properties": {"value": {"type": "string", "maxLength": 30}},
                "required": ["value"], "additionalProperties": False,
            },
            permission="propose_change", requires_approval=True,
        ), handler=dangerous_write,
    )
    approvals = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    runtime = ToolExecutionEngine(registry, mode="live", approval_store=approvals)
    return runtime, approvals, dangerous_write, calls


def test_agent_creates_pending_request_and_does_not_execute_sensitive_tool(tmp_path):
    runtime, approvals, tool, calls = make_runtime(tmp_path)
    engine = GeoLinkAgentEngine(
        gateway=NeverGateway(), tools=[tool], tool_execution_engine=runtime,
        tool_actor_id="chat-session-1",
    )
    result, ok = engine._execute_tool_call("demo.write", {"value": "hello"}, tool, "general")
    assert ok is False
    assert result["status"] == "approval_pending"
    assert result["approval_request_id"]
    assert calls == []
    pending = approvals.list_requests(status="pending")
    assert len(pending) == 1
    assert pending[0]["requested_by"] == "chat-session-1"


def test_approved_exact_call_is_consumed_once_on_retry(tmp_path):
    runtime, approvals, tool, calls = make_runtime(tmp_path)
    engine = GeoLinkAgentEngine(
        gateway=NeverGateway(), tools=[tool], tool_execution_engine=runtime,
        tool_actor_id="chat-session-2",
    )
    first, ok = engine._execute_tool_call("demo.write", {"value": "hello"}, tool, "general")
    assert ok is False
    request_id = first["approval_request_id"]
    assert approvals.decide(
        request_id, decision="approve", decided_by="owner-1", decided_role="admin",
    )["ok"] is True
    second, ok = engine._execute_tool_call("demo.write", {"value": "hello"}, tool, "general")
    assert ok is True
    assert second["status"] == "completed"
    assert calls == ["hello"]
    assert approvals.get_request(request_id)["status"] == "consumed"


def test_approval_is_bound_to_exact_arguments_and_cannot_be_replayed(tmp_path):
    runtime, approvals, tool, calls = make_runtime(tmp_path)
    engine = GeoLinkAgentEngine(
        gateway=NeverGateway(), tools=[tool], tool_execution_engine=runtime,
        tool_actor_id="chat-session-3",
    )
    first, _ = engine._execute_tool_call("demo.write", {"value": "original"}, tool, "general")
    request_id = first["approval_request_id"]
    approvals.decide(request_id, decision="approve", decided_by="owner-2", decided_role="admin")
    changed, ok = engine._execute_tool_call("demo.write", {"value": "changed"}, tool, "general")
    assert ok is False
    assert changed["status"] == "approval_pending"
    assert calls == []
    first_use, ok = engine._execute_tool_call("demo.write", {"value": "original"}, tool, "general")
    assert ok is True
    assert first_use["status"] == "completed"
    assert calls == ["original"]
    replay, ok = engine._execute_tool_call("demo.write", {"value": "original"}, tool, "general")
    assert ok is False
    assert replay["status"] == "approval_pending"
    assert calls == ["original"]


def test_self_approval_remains_denied(tmp_path):
    approvals = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    request = approvals.create_request(
        tool_name="demo.write", actor_role="general", requested_by="same-actor",
        arguments={"value": "hello"},
        definition={"name": "demo.write", "permission": "propose_change"},
    )
    result = approvals.decide(
        request["request_id"], decision="approve", decided_by="same-actor",
        decided_role="admin",
    )
    assert result["status"] == "self_approval_denied"

def test_repeated_blocked_call_reuses_same_pending_approval(tmp_path):
    runtime, approvals, tool, calls = make_runtime(tmp_path)
    engine = GeoLinkAgentEngine(
        gateway=NeverGateway(), tools=[tool], tool_execution_engine=runtime,
        tool_actor_id="chat-session-dedupe",
    )
    first, first_ok = engine._execute_tool_call(
        "demo.write", {"value": "same"}, tool, "general",
    )
    second, second_ok = engine._execute_tool_call(
        "demo.write", {"value": "same"}, tool, "general",
    )

    assert first_ok is False and second_ok is False
    assert first["status"] == second["status"] == "approval_pending"
    assert first["approval_request_id"] == second["approval_request_id"]
    assert len(approvals.list_requests(status="pending")) == 1
    assert calls == []

def test_approval_preview_hides_credentials_urls_paths_queries_and_prompts(tmp_path):
    from approval_store import ApprovalStore

    store = ApprovalStore(str(tmp_path / "preview.sqlite3"))
    request = store.create_request(
        tool_name="demo.write", actor_role="general", requested_by="chat-preview",
        arguments={
            "method": "POST",
            "url": "https://private.example/path",
            "db_url": "postgresql://user:password@host/db",
            "api_key": "do-not-show",
            "sql_query": "SELECT secret_column FROM users",
            "prompt": "private prompt",
            "count": 3,
        },
        definition={"name": "demo.write"},
    )
    item = store.get_request(request["request_id"])
    preview = item["arguments_preview"]
    assert preview["method"] == "POST"
    assert preview["count"] == 3
    for key in ("url", "db_url", "api_key", "sql_query", "prompt"):
        assert preview[key] == "[HIDDEN]"
    assert "private.example" not in str(preview)
    assert "do-not-show" not in str(preview)


def test_safe_preview_uses_allowlist_for_all_free_form_values(tmp_path):
    from approval_store import ApprovalStore

    store = ApprovalStore(str(tmp_path / "strict-preview.sqlite3"))
    request = store.create_request(
        tool_name="demo.write", actor_role="general", requested_by="preview-allowlist",
        arguments={
            "method": "POST",
            "format": "json",
            "count": 4,
            "comment": "private free-form note",
            "content": "secret payload",
            "command": "cat /etc/passwd",
            "recipient": "private@example.invalid",
            "path_hint": "/private/home",
            "mode": "unsafe mode with spaces",
        },
        definition={"name": "demo.write"},
    )
    preview = store.get_request(request["request_id"])["arguments_preview"]
    assert preview["method"] == "POST"
    assert preview["format"] == "json"
    assert preview["count"] == 4
    for key in ("comment", "content", "command", "recipient", "path_hint", "mode"):
        assert preview[key] == "[HIDDEN]"
    assert "private free-form note" not in str(preview)
    assert "secret payload" not in str(preview)
    assert "cat /etc/passwd" not in str(preview)
    assert "private@example.invalid" not in str(preview)
