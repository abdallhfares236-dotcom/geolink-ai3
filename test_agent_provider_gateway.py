import pytest

from agent_protocol import AgentMessage, AgentToolCall, AgentToolSpec
from agent_gateway_factory import (
    LOCAL_MODEL_LABEL,
    OPENROUTER_FREE_PREFIX,
    available_agent_models,
    create_agent_gateway,
)
from agent_provider_gateway import AgentProviderError, OpenRouterFreeAgentGateway


def _env(**extra):
    return {
        "OPENROUTER_API_KEY": "test-only-key",
        "GEOLINK_ALLOW_FREE_CALLS": "true",
        "GEOLINK_ALLOWED_PROVIDERS": "openrouter",
        "GEOLINK_OPENROUTER_FREE_MODEL": "openai/gpt-oss-20b:free",
        **extra,
    }


def _tool():
    return AgentToolSpec(
        "workspace.read",
        "Read an approved workspace file",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
    )


def test_openrouter_free_gateway_normalizes_tool_calls_without_executing_them():
    captured = {}

    def transport(**kwargs):
        captured.update(kwargs)
        return {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {
                    "content": "",
                    "tool_calls": [{
                        "id": "call-123",
                        "type": "function",
                        "function": {
                            "name": "workspace.read",
                            "arguments": '{"path":"README.md"}',
                        },
                    }],
                },
            }],
            "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15},
        }

    gateway = OpenRouterFreeAgentGateway(
        "openai/gpt-oss-20b:free", environ=_env(), transport=transport
    )
    turn = gateway.generate_agent_step(
        [AgentMessage(role="user", content="read README")], tools=[_tool()]
    )

    assert turn.tool_calls == (
        AgentToolCall("call-123", "workspace.read", {"path": "README.md"}),
    )
    assert turn.usage == {"input_tokens": 11, "output_tokens": 4, "total_tokens": 15}
    assert captured["url"] == OpenRouterFreeAgentGateway.ENDPOINT
    assert captured["headers"]["Authorization"] == "Bearer test-only-key"
    assert captured["body"]["tools"][0]["function"]["name"] == "workspace.read"


def test_openrouter_free_gateway_preserves_tool_call_history():
    history = [
        AgentMessage(role="user", content="read a file"),
        AgentMessage(
            role="assistant",
            tool_calls=(AgentToolCall("call-old", "workspace.read", {"path": "old.txt"}),),
        ),
        AgentMessage(
            role="tool",
            content='{"ok":true}',
            tool_call_id="call-old",
            name="workspace.read",
        ),
    ]
    payload = {"choices": [{"message": {"content": "Done."}}]}
    gateway = OpenRouterFreeAgentGateway(
        "openai/gpt-oss-20b:free", environ=_env(), transport=lambda **_: payload
    )
    turn = gateway.generate_agent_step(history, tools=[_tool()])
    assert turn.content == "Done."


def test_openrouter_rejects_undeclared_tools_and_invalid_arguments():
    bad_tool = {"choices": [{"message": {"tool_calls": [{
        "id": "call-1",
        "function": {"name": "admin.delete", "arguments": "{}"},
    }]}}]}
    gateway = OpenRouterFreeAgentGateway(
        "openai/gpt-oss-20b:free", environ=_env(), transport=lambda **_: bad_tool
    )
    with pytest.raises(AgentProviderError, match="undeclared"):
        gateway.generate_agent_step([AgentMessage(role="user", content="do it")], tools=[_tool()])

    bad_args = {"choices": [{"message": {"tool_calls": [{
        "id": "call-2",
        "function": {"name": "workspace.read", "arguments": '["not","object"]'},
    }]}}]}
    gateway = OpenRouterFreeAgentGateway(
        "openai/gpt-oss-20b:free", environ=_env(), transport=lambda **_: bad_args
    )
    with pytest.raises(AgentProviderError, match="JSON object"):
        gateway.generate_agent_step([AgentMessage(role="user", content="read")], tools=[_tool()])


def test_openrouter_free_gateway_rejects_paid_or_unapproved_routes():
    with pytest.raises(AgentProviderError):
        OpenRouterFreeAgentGateway("openai/gpt-oss-20b", environ=_env())
    with pytest.raises(AgentProviderError):
        OpenRouterFreeAgentGateway(
            "openai/gpt-oss-20b:free",
            environ=_env(GEOLINK_ALLOW_FREE_CALLS="false"),
        )
    with pytest.raises(AgentProviderError):
        OpenRouterFreeAgentGateway(
            "openai/gpt-oss-20b:free",
            environ=_env(GEOLINK_ALLOWED_PROVIDERS=""),
        )
    with pytest.raises(AgentProviderError):
        OpenRouterFreeAgentGateway(
            "openai/gpt-oss-20b:free",
            environ={**_env(), "OPENROUTER_API_KEY": ""},
        )


def test_chat_model_choices_hide_openrouter_until_policy_and_credential_are_present():
    assert available_agent_models({}) == [
        "gemini-3.5-flash-lite", LOCAL_MODEL_LABEL
    ]
    enabled = available_agent_models(_env())
    assert enabled == [
        "gemini-3.5-flash-lite",
        OPENROUTER_FREE_PREFIX + "openai/gpt-oss-20b:free",
        LOCAL_MODEL_LABEL,
    ]
    assert create_agent_gateway(
        OPENROUTER_FREE_PREFIX + "openai/gpt-oss-20b:free", environ=_env()
    ).model_name == "openai/gpt-oss-20b:free"
