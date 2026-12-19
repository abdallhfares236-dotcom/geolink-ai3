import pytest

from agent_engine import GeoLinkAgentEngine
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


class NeverGateway:
    MODE_PROFILES = {"متكيف": {}}


def callable_tool_calls():
    calls = []

    def demo_safe(message: str):
        calls.append(message)
        return {"echo": message}

    return demo_safe, calls


def test_agent_refuses_raw_callable_execution_without_governed_runtime():
    tool, calls = callable_tool_calls()
    engine = GeoLinkAgentEngine(gateway=NeverGateway(), tools=[tool])

    result, ok = engine._execute_tool_call(
        "demo.safe", {"message": "hello"}, tool, "general",
    )

    assert ok is False
    assert result["status"] == "tool_runtime_unavailable"
    assert calls == []


def test_agent_routes_tool_calls_through_governed_runtime_mock_mode():
    tool, calls = callable_tool_calls()
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="demo.safe",
            description="Safe test tool",
            input_schema={
                "type": "object",
                "properties": {"message": {"type": "string", "maxLength": 40}},
                "required": ["message"],
                "additionalProperties": False,
            },
            permission="execute_safe",
        ),
        handler=tool,
    )
    runtime = ToolExecutionEngine(registry, mode="mock")
    engine = GeoLinkAgentEngine(
        gateway=NeverGateway(), tools=[tool], tool_execution_engine=runtime,
        tool_actor_id="trusted-session-1",
    )

    result, ok = engine._execute_tool_call(
        "demo.safe", {"message": "hello"}, tool, "general",
    )

    assert ok is True
    assert result["status"] == "simulated"
    assert calls == []


def test_agent_tool_permission_denial_prevents_handler_execution():
    tool, calls = callable_tool_calls()
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="demo.safe",
            description="Change requiring coder permission",
            input_schema={
                "type": "object",
                "properties": {"message": {"type": "string", "maxLength": 40}},
                "required": ["message"],
                "additionalProperties": False,
            },
            permission="propose_change",
        ),
        handler=tool,
    )
    runtime = ToolExecutionEngine(registry, mode="live")
    engine = GeoLinkAgentEngine(
        gateway=NeverGateway(), tools=[tool], tool_execution_engine=runtime,
    )

    result, ok = engine._execute_tool_call(
        "demo.safe", {"message": "hello"}, tool, "researcher",
    )

    assert ok is False
    assert result["status"] == "denied"
    assert calls == []


def test_agent_trace_redacts_secret_fields_recursively():
    safe = GeoLinkAgentEngine._safe_trace_value({
        "api_key": "hidden",
        "nested": {"access_token": "also-hidden", "label": "visible"},
    })
    assert safe == {
        "api_key": "[REDACTED]",
        "nested": {"access_token": "[REDACTED]", "label": "visible"},
    }

def test_ui_builder_role_has_explicit_change_permission():
    tool, calls = callable_tool_calls()
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="demo.safe",
            description="UI change tool",
            input_schema={
                "type": "object",
                "properties": {"message": {"type": "string", "maxLength": 40}},
                "required": ["message"],
                "additionalProperties": False,
            },
            permission="propose_change",
        ),
        handler=tool,
    )
    runtime = ToolExecutionEngine(registry, mode="live")
    engine = GeoLinkAgentEngine(
        gateway=NeverGateway(), tools=[tool], tool_execution_engine=runtime,
    )

    result, ok = engine._execute_tool_call(
        "demo.safe", {"message": "update layout"}, tool, "ui_builder",
    )

    assert ok is True
    assert result["status"] == "completed"
    assert calls == ["update layout"]
