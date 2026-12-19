import json
import urllib.request
from types import SimpleNamespace

import pytest

from agent_protocol import AgentMessage, AgentModelTurn, AgentToolCall, AgentToolSpec
from conversation_model_router import ConversationAgentGateway, ConversationModelRouter
from model_gateway import ModelGateway
from provider_registry import ProviderRegistry


def test_openai_compatible_agent_history_serializes_tool_calls_and_results():
    messages = [
        AgentMessage(role="user", content="compute"),
        AgentMessage(
            role="assistant",
            tool_calls=(AgentToolCall("call-1", "calculator", {"expression": "1+1"}),),
        ),
        AgentMessage(
            role="tool",
            content='{"ok": true}',
            tool_call_id="call-1",
            name="calculator",
        ),
    ]

    serialized = ModelGateway._agent_openai_messages(messages)

    assert serialized[1]["tool_calls"][0]["function"]["name"] == "calculator"
    assert json.loads(serialized[1]["tool_calls"][0]["function"]["arguments"]) == {
        "expression": "1+1"
    }
    assert serialized[2]["role"] == "tool"
    assert serialized[2]["tool_call_id"] == "call-1"


def test_anthropic_agent_history_groups_tool_results_and_preserves_raw_assistant_blocks():
    raw_blocks = [
        {"type": "text", "text": "I will calculate."},
        {"type": "tool_use", "id": "tool-1", "name": "calculator", "input": {"x": 2}},
    ]
    messages = [
        AgentMessage(role="system", content="Be concise."),
        AgentMessage(role="user", content="calculate"),
        AgentMessage(
            role="assistant",
            content="I will calculate.",
            tool_calls=(AgentToolCall("tool-1", "calculator", {"x": 2}),),
            provider_payload=raw_blocks,
        ),
        AgentMessage(role="tool", content='{"value": 4}', tool_call_id="tool-1",
                     name="calculator"),
    ]

    serialized, system = ModelGateway._agent_anthropic_messages(messages)

    assert system == "Be concise."
    assert serialized[1]["content"] == raw_blocks
    assert serialized[2]["content"][0]["type"] == "tool_result"
    assert serialized[2]["content"][0]["tool_use_id"] == "tool-1"


def test_provider_response_parsers_normalize_openai_and_anthropic_tool_calls():
    openai_turn = ModelGateway._parse_openai_agent_turn({
        "choices": [{
            "message": {
                "content": "calling tool",
                "tool_calls": [{
                    "id": "call-2",
                    "function": {
                        "name": "calculator",
                        "arguments": '{"x": 3}',
                    },
                }],
            },
            "finish_reason": "tool_calls",
        }],
        "usage": {"prompt_tokens": 7, "completion_tokens": 4, "total_tokens": 11},
    })
    anthropic_turn = ModelGateway._parse_anthropic_agent_turn({
        "content": [
            {"type": "text", "text": "calling tool"},
            {"type": "tool_use", "id": "tool-3", "name": "calculator", "input": {"x": 5}},
        ],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 8, "output_tokens": 3},
    })

    assert openai_turn.tool_calls[0].arguments == {"x": 3}
    assert openai_turn.usage["total_tokens"] == 11
    assert anthropic_turn.tool_calls[0].id == "tool-3"
    assert anthropic_turn.usage["total_tokens"] == 11


def test_openrouter_free_agent_request_is_single_attempt_and_normalized(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-only-key")
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return json.dumps({
                "choices": [{
                    "message": {
                        "content": "",
                        "tool_calls": [{
                            "id": "call-free-1",
                            "function": {
                                "name": "calculator",
                                "arguments": '{"expression":"2+2"}',
                            },
                        }],
                    },
                    "finish_reason": "tool_calls",
                }],
                "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
            }).encode()

    class FakeOpener:
        def open(self, request, timeout):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["body"] = json.loads(request.data.decode())
            captured["timeout"] = timeout
            return FakeResponse()

    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: FakeOpener())
    gateway = ModelGateway()
    spec = AgentToolSpec(
        name="calculator",
        description="Safe calculator",
        input_schema={
            "type": "object",
            "properties": {"expression": {"type": "string"}},
            "required": ["expression"],
            "additionalProperties": False,
        },
    )

    turn = gateway.generate_agent_step(
        provider="openrouter",
        model_name="mistralai/example:free",
        messages=[AgentMessage(role="user", content="calculate 2+2")],
        tools=[spec],
        explicitly_approved=True,
    )

    assert captured["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer test-only-key"
    assert captured["body"]["model"] == "mistralai/example:free"
    assert captured["body"]["parallel_tool_calls"] is False
    assert captured["body"]["max_tokens"] == 2048
    assert turn.tool_calls[0].arguments == {"expression": "2+2"}
    assert turn.usage["total_tokens"] == 12


def test_paid_agent_adapter_fails_closed_without_verified_budget_guard(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-only-key")
    gateway = ModelGateway()

    with pytest.raises(PermissionError):
        gateway.generate_agent_step(
            provider="anthropic",
            model_name="claude-test",
            messages=[AgentMessage(role="user", content="hello")],
            explicitly_approved=True,
        )


def test_conversation_router_requires_explicit_free_provider_approval(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-only-key")

    class FakeGateway:
        PROVIDER_DEFAULTS = ModelGateway.PROVIDER_DEFAULTS

        def __init__(self):
            self.calls = []

        def generate(self, **kwargs):
            return {"ok": True, "text": "unused"}

        def generate_agent_step(self, **kwargs):
            self.calls.append(kwargs)
            return AgentModelTurn(content="free model response")

    fake = FakeGateway()
    router = ConversationModelRouter(
        gateway=fake,
        registry=ProviderRegistry(environ={"OPENROUTER_API_KEY": "test-only-key"}),
    )
    messages = [AgentMessage(role="user", content="hello")]
    model = "mistralai/example:free"

    denied = router.generate_agent_step(
        provider="openrouter", model_name=model, messages=messages,
        explicitly_approved=False,
    )
    allowed = router.generate_agent_step(
        provider="openrouter", model_name=model, messages=messages,
        explicitly_approved=True,
    )
    paid = router.generate_agent_step(
        provider="openai", model_name="gpt-4o-mini", messages=messages,
        explicitly_approved=True,
    )

    assert denied["ok"] is False
    assert allowed["ok"] is True
    assert allowed["turn"].content == "free model response"
    assert paid["ok"] is False
    assert len(fake.calls) == 1


def test_conversation_agent_gateway_satisfies_neutral_protocol(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-only-key")

    class FakeGateway:
        PROVIDER_DEFAULTS = ModelGateway.PROVIDER_DEFAULTS

        def generate(self, **kwargs):
            return {"ok": True, "text": "unused"}

        def generate_agent_step(self, **kwargs):
            return AgentModelTurn(content="approved free turn")

    router = ConversationModelRouter(
        gateway=FakeGateway(),
        registry=ProviderRegistry(environ={"OPENROUTER_API_KEY": "test-only-key"}),
    )
    adapter = ConversationAgentGateway(
        router, "openrouter", "mistralai/example:free", explicitly_approved=True,
    )
    turn = adapter.generate_agent_step([AgentMessage(role="user", content="hello")])

    assert turn.content == "approved free turn"

def test_agent_gateway_rejects_invalid_roles_tool_results_and_duplicate_tool_names():
    gateway = ModelGateway()
    with pytest.raises(ValueError):
        gateway.generate_agent_step(
            provider="openrouter", model_name="mistralai/example:free",
            messages=[AgentMessage(role="developer", content="bad")],
            explicitly_approved=True,
        )
    with pytest.raises(ValueError):
        gateway.generate_agent_step(
            provider="openrouter", model_name="mistralai/example:free",
            messages=[AgentMessage(role="tool", content="{}", name="calculator")],
            explicitly_approved=True,
        )
    spec = AgentToolSpec("calculator", "safe", {"type": "object"})
    with pytest.raises(ValueError):
        gateway.generate_agent_step(
            provider="openrouter", model_name="mistralai/example:free",
            messages=[AgentMessage(role="user", content="hello")],
            tools=[spec, spec], explicitly_approved=True,
        )
