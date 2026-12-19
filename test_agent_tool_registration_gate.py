from agent_engine import GeoLinkAgentEngine
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


def _tool():
    def safe_tool(value: str):
        return {"value": value}
    return safe_tool


def test_agent_only_advertises_tools_registered_in_governed_runtime():
    tool = _tool()
    unregistered = GeoLinkAgentEngine(gateway=object(), tools=[tool])
    assert unregistered._tools_for_role("general") == ([], {})

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="safe_tool",
            description="Test tool",
            input_schema={
                "type": "object",
                "properties": {"value": {"type": "string", "maxLength": 20}},
                "required": ["value"],
                "additionalProperties": False,
            },
            permission="execute_safe",
        ),
        handler=tool,
    )
    runtime = ToolExecutionEngine(registry, mode="mock")
    registered = GeoLinkAgentEngine(
        gateway=object(), tools=[tool], tool_execution_engine=runtime,
    )
    ordered, mapping = registered._tools_for_role("general")
    assert ordered == [tool]
    assert mapping == {"safe_tool": tool}
