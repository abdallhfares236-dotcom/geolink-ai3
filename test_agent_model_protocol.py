from types import SimpleNamespace

from agent_protocol import AgentMessage, AgentModelTurn, AgentToolCall, AgentToolSpec
from agent_engine import GeoLinkAgentEngine
from model_gateway import GeminiGateway
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


def test_gemini_gateway_implements_normalized_protocol_without_auto_execution():
    class FakeModels:
        def generate_content(self, **kwargs):
            self.kwargs = kwargs
            return SimpleNamespace(
                function_calls=[SimpleNamespace(name="safe_tool", args={"value": "ok"}, id="call-1")],
                text="",
                candidates=[],
                usage_metadata=None,
            )

    gateway = GeminiGateway.__new__(GeminiGateway)
    gateway.model_name = "test-gemini"
    gateway.client = SimpleNamespace(models=FakeModels())
    spec = AgentToolSpec(
        name="safe_tool",
        description="Safe tool",
        input_schema={
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
            "additionalProperties": False,
        },
    )

    turn = gateway.generate_agent_step(
        [AgentMessage(role="user", content="run the safe tool")],
        tools=[spec],
    )

    assert isinstance(turn, AgentModelTurn)
    assert len(turn.tool_calls) == 1
    assert turn.tool_calls[0].id == "call-1"
    assert turn.tool_calls[0].name == "safe_tool"
    config = gateway.client.models.kwargs["config"]
    assert config.automatic_function_calling.disable is True
    declaration = config.tools[0].function_declarations[0]
    assert declaration.name == "safe_tool"


def test_gemini_gateway_preserves_assistant_calls_and_tool_results():
    messages = [
        AgentMessage(role="user", content="calculate"),
        AgentMessage(
            role="assistant",
            tool_calls=(AgentToolCall("call-1", "safe_tool", {"value": 3}),),
        ),
        AgentMessage(
            role="tool",
            content='{"ok": true, "result": 3}',
            tool_call_id="call-1",
            name="safe_tool",
        ),
    ]

    contents = GeminiGateway._agent_messages_to_contents(messages)

    assert [item.role for item in contents] == ["user", "model", "user"]
    assert contents[1].parts[0].function_call.name == "safe_tool"
    assert contents[2].parts[0].function_response.name == "safe_tool"


def test_agent_engine_uses_normalized_turns_and_governed_runtime():
    executed = []

    def safe_tool(value: str):
        executed.append(value)
        return {"value": value}

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="safe_tool",
            description="Safe tool",
            input_schema={
                "type": "object",
                "properties": {"value": {"type": "string", "maxLength": 20}},
                "required": ["value"],
                "additionalProperties": False,
            },
            permission="execute_safe",
        ),
        handler=safe_tool,
    )
    runtime = ToolExecutionEngine(registry, mode="mock")

    class FakeAgentGateway:
        MODE_PROFILES = {"متكيف": {}}

        def __init__(self):
            self.turns = 0
            self.history = []

        def generate_agent_step(self, messages, tools=None, mode="متكيف"):
            self.history.append((tuple(messages), tuple(tools or ())))
            self.turns += 1
            if self.turns == 1:
                assert tools and tools[0].name == "safe_tool"
                return AgentModelTurn(
                    tool_calls=(AgentToolCall("call-1", "safe_tool", {"value": "hello"}),)
                )
            return AgentModelTurn(content="The tool was safely simulated.")

    gateway = FakeAgentGateway()
    engine = GeoLinkAgentEngine(
        gateway=gateway,
        tools=[safe_tool],
        tool_execution_engine=runtime,
        actor_context_provider=lambda: {"authenticated": True, "subject": "test-chat-actor"},
        max_self_corrections=0,
    )

    result = engine.ask_with_trace("use the safe tool", role="general")

    assert result["trace"][0]["ok"] is True
    assert result["trace"][0]["result"]["status"] == "simulated"
    assert result["answer"] == "The tool was safely simulated."
    assert executed == []
    second_history = gateway.history[1][0]
    assert second_history[-2].role == "assistant"
    assert second_history[-1].role == "tool"
    assert second_history[-1].tool_call_id == "call-1"
