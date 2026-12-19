from agent_tool_runtime_factory import build_agent_tool_runtime
from math_engine import MATH_TOOLS
from tool_runtime import ToolRegistry
from agent_engine import GeoLinkAgentEngine


class NeverGateway:
    MODE_PROFILES = {"متكيف": {}}


def test_application_runtime_registers_math_tools_as_safe_live_tools(tmp_path):
    runtime = build_agent_tool_runtime(
        tools=MATH_TOOLS,
        audit_database_path=str(tmp_path / "audit.sqlite3"),
        approval_database_path=str(tmp_path / "approvals.sqlite3"),
    )

    result = runtime.execute(
        "describe_numeric_series", {"values": [1, 2, 3]}, actor_role="general",
        actor_id="chat-session-1",
    )

    assert result["ok"] is True
    assert result["status"] == "completed"
    assert result["result"]["mean"] == 2


def test_application_runtime_requires_durable_approval_for_sensitive_tools(tmp_path):
    from tools import call_rest_api

    runtime = build_agent_tool_runtime(
        tools=[call_rest_api],
        audit_database_path=str(tmp_path / "audit.sqlite3"),
        approval_database_path=str(tmp_path / "approvals.sqlite3"),
    )

    result = runtime.execute(
        "call_rest_api", {"url": "https://example.com", "method": "GET"},
        actor_role="general", actor_id="chat-session-2",
    )

    assert result["ok"] is False
    assert result["status"] == "approval_required"


def test_agent_engine_uses_application_runtime_instead_of_raw_callable(tmp_path):
    from math_engine import describe_numeric_series

    runtime = build_agent_tool_runtime(
        tools=[describe_numeric_series],
        audit_database_path=str(tmp_path / "audit.sqlite3"),
        approval_database_path=str(tmp_path / "approvals.sqlite3"),
    )
    engine = GeoLinkAgentEngine(
        gateway=NeverGateway(), tools=[describe_numeric_series],
        tool_execution_engine=runtime, tool_actor_id="chat-session-3",
    )

    result, ok = engine._execute_tool_call(
        "describe_numeric_series", {"values": [2, 4]}, describe_numeric_series, "general",
    )

    assert ok is True
    assert result["status"] == "completed"
    assert result["result"]["mean"] == 3


def test_new_unclassified_tool_is_not_permissive(tmp_path):
    def future_action(name: str):
        return {"name": name}

    runtime = build_agent_tool_runtime(
        tools=[future_action],
        audit_database_path=str(tmp_path / "audit.sqlite3"),
        approval_database_path=str(tmp_path / "approvals.sqlite3"),
    )
    result = runtime.execute(
        "future_action", {"name": "x"}, actor_role="general", actor_id="chat-session-4",
    )

    assert result["status"] == "approval_required"

def test_paid_image_generation_remains_locked_even_with_approval_workflow(tmp_path):
    from agent_tool_runtime_factory import _definition_for
    from tools import generate_image_file

    definition = _definition_for(generate_image_file)

    assert definition.permission == "approve_sensitive"
    assert definition.requires_approval is True
