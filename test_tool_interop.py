"""Cross-provider tool schema and execution-bridge regression tests."""
import pytest

from tool_interop import ToolInteropAdapter, ToolInteropError
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string", "maxLength": 100}},
    "required": ["query"],
    "additionalProperties": False,
}


def build_registry(calls):
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="research.lookup",
            description="Look up a research topic.",
            input_schema=SCHEMA,
            permission="read",
            idempotent=True,
        ),
        handler=lambda query: calls.append(query) or {"answer": query},
    )
    return registry


def test_registry_exports_provider_neutral_tool_contracts():
    adapter = ToolInteropAdapter(build_registry([]))
    responses = adapter.openai_responses_tools()
    chat = adapter.openai_chat_completions_tools()
    gemini = adapter.gemini_function_declarations()

    assert responses[0]["type"] == "function"
    assert responses[0]["name"] == "research.lookup"
    assert responses[0]["parameters"]["required"] == ["query"]
    assert chat[0]["function"]["name"] == "research.lookup"
    assert gemini[0]["name"] == "research.lookup"
    assert gemini[0]["parameters"]["properties"]["query"]["type"] == "string"


@pytest.mark.parametrize(
    ("raw", "protocol", "call_id"),
    [
        ({"type": "function_call", "call_id": "resp_1", "name": "research.lookup",
          "arguments": "{\\"query\\":\\"MCP\\"}"}, "openai_responses", "resp_1"),
        ({"id": "call_1", "type": "function", "function": {
            "name": "research.lookup", "arguments": "{\\"query\\":\\"A2A\\"}"}},
         "openai_chat_completions", "call_1"),
        ({"name": "research.lookup", "args": {"query": "Gemini"}}, "gemini", None),
    ],
)
def test_normalize_provider_tool_calls(raw, protocol, call_id):
    adapter = ToolInteropAdapter(build_registry([]))
    call = adapter.normalize_call(raw)
    assert call.protocol == protocol
    assert call.call_id == call_id
    assert call.arguments["query"] in {"MCP", "A2A", "Gemini"}


def test_model_tool_call_dispatches_only_through_governed_engine():
    calls = []
    registry = build_registry(calls)
    engine = ToolExecutionEngine(registry, mode="live")
    adapter = ToolInteropAdapter(registry)

    call, result = adapter.dispatch(
        engine,
        {"type": "function_call", "call_id": "resp_2", "name": "research.lookup",
         "arguments": {"query": "approved path"}},
        actor_role="researcher",
    )

    assert result["ok"] is True
    assert result["status"] == "completed"
    assert calls == ["approved path"]
    output = adapter.format_result(call, result)
    assert output["type"] == "function_call_output"
    assert output["call_id"] == "resp_2"


def test_unregistered_or_malformed_calls_never_reach_handlers():
    calls = []
    adapter = ToolInteropAdapter(build_registry(calls))
    with pytest.raises(ToolInteropError):
        adapter.normalize_call({"name": "system.shell", "args": {"cmd": "id"}})
    with pytest.raises(ToolInteropError):
        adapter.normalize_call({"name": "research.lookup", "args": "{broken"})
    assert calls == []
