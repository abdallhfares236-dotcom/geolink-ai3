import pytest

from agent_engine import GeoLinkAgentEngine
from agent_gateway_factory import OPENROUTER_FREE_PREFIX, create_agent_gateway
from agent_protocol import AgentModelGateway
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


def test_free_provider_turn_executes_only_through_governed_tool_runtime():
    executed = []
    requests = []

    def demo_safe(message: str):
        executed.append(message)
        return {"echo": message}

    def transport(**request):
        requests.append(request)
        if len(requests) == 1:
            return {"choices": [{"finish_reason": "tool_calls", "message": {
                "content": "", "tool_calls": [{"id": "call_demo_1", "function": {
                    "name": "demo_safe", "arguments": '{"message":"hello from the agent"}'
                }}]}}], "usage": {"prompt_tokens": 10, "completion_tokens": 4}}
        return {"choices": [{"finish_reason": "stop", "message": {
            "content": "The governed tool completed successfully and returned the expected result."
        }}], "usage": {"prompt_tokens": 18, "completion_tokens": 12}}

    env = {"GEOLINK_ALLOW_FREE_CALLS": "true", "GEOLINK_ALLOWED_PROVIDERS": "openrouter",
           "GEOLINK_OPENROUTER_FREE_MODEL": "vendor/model:free", "OPENROUTER_API_KEY": "test-token"}
    gateway = create_agent_gateway(OPENROUTER_FREE_PREFIX + "vendor/model:free", environ=env)
    assert isinstance(gateway, AgentModelGateway)

    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="demo_safe", description="A bounded harmless test operation.",
        input_schema={"type": "object", "properties": {"message": {"type": "string", "maxLength": 80}},
                      "required": ["message"], "additionalProperties": False},
        permission="execute_safe", requires_approval=False, idempotent=True,
    ), handler=demo_safe)
    runtime = ToolExecutionEngine(registry, mode="live")
    gateway.transport = transport
    engine = GeoLinkAgentEngine(gateway=gateway, tools=[demo_safe],
        tool_execution_engine=runtime, tool_actor_id="trusted-test-session",
        max_turns=3, max_self_corrections=0, min_quality_score=0)

    result = engine.ask_with_trace("Use the safe tool and report its result.", role="general")

    assert len(requests) == 2
    assert executed == ["hello from the agent"]
    assert result["trace"][0]["tool"] == "demo_safe"
    assert result["trace"][0]["ok"] is True
    assert result["trace"][0]["result"]["status"] == "completed"
    assert "completed successfully" in result["answer"]
    assert requests[1]["body"]["messages"][-1]["role"] == "tool"
    assert requests[1]["body"]["messages"][-1]["tool_call_id"] == "call_demo_1"


def test_free_provider_cannot_be_selected_without_deployment_allowlist():
    env = {"GEOLINK_OPENROUTER_FREE_MODEL": "vendor/model:free", "OPENROUTER_API_KEY": "test-token"}
    with pytest.raises(Exception):
        create_agent_gateway(OPENROUTER_FREE_PREFIX + "vendor/model:free", environ=env)
