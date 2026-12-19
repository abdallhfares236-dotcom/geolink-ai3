import pytest

from conversation_model_router import ConversationModelRouter
from conversation_router import classify_request, parse_chat_command
from model_gateway import ModelGateway
from provider_registry import ProviderRegistry


class FakeGateway:
    PROVIDER_DEFAULTS = ModelGateway.PROVIDER_DEFAULTS

    def __init__(self, result=None):
        self.calls = []
        self.result = result or {"ok": True, "text": "safe answer", "provider": "openai",
                                 "model": "gpt-4o-mini", "attempts": 1}

    def generate(self, **kwargs):
        self.calls.append(kwargs)
        return dict(self.result)


def test_paid_provider_is_denied_without_explicit_one_shot_approval():
    gateway = FakeGateway()
    router = ConversationModelRouter(
        gateway=gateway, registry=ProviderRegistry({"OPENAI_API_KEY": "test-secret"})
    )
    result = router.generate_once(provider="openai", prompt="hello")
    assert result["ok"] is False
    assert gateway.calls == []


def test_paid_provider_remains_blocked_even_with_one_shot_approval_without_budget_guard():
    gateway = FakeGateway()
    router = ConversationModelRouter(
        gateway=gateway, registry=ProviderRegistry({"OPENAI_API_KEY": "test-secret"})
    )
    result = router.generate_once(
        provider="openai", prompt="hello", explicitly_approved=True
    )
    assert result["ok"] is False
    assert "سقف تكلفة" in result["error"]
    assert gateway.calls == []


def test_openrouter_requires_explicit_free_model_and_approval():
    gateway = FakeGateway()
    router = ConversationModelRouter(
        gateway=gateway, registry=ProviderRegistry({"OPENROUTER_API_KEY": "test-secret"})
    )
    denied = router.generate_once(
        provider="openrouter", model_name="meta-llama/model:free",
        prompt="hello", explicitly_approved=False,
    )
    assert denied["ok"] is False
    assert gateway.calls == []
    accepted = router.generate_once(
        provider="openrouter", model_name="meta-llama/model:free",
        prompt="hello", explicitly_approved=True,
    )
    assert accepted["ok"] is True
    assert gateway.calls[0]["model_name"] == "meta-llama/model:free"


def test_missing_credentials_fail_before_gateway_call():
    gateway = FakeGateway()
    router = ConversationModelRouter(gateway=gateway, registry=ProviderRegistry({}))
    result = router.generate_once(
        provider="gemini", prompt="hello", explicitly_approved=True
    )
    assert result["ok"] is False
    assert gateway.calls == []


def test_mock_provider_does_not_require_paid_approval():
    gateway = FakeGateway({"ok": True, "text": "local result", "is_mock": True})
    router = ConversationModelRouter(gateway=gateway, registry=ProviderRegistry({}))
    result = router.generate_once(provider="mock", prompt="hello")
    assert result["ok"] is True
    assert result["is_mock"] is True
    assert "max_retries" not in gateway.calls[0]


def test_one_shot_chat_command_preserves_provider_model_and_prompt():
    message = "/ask-once openrouter meta-llama/model:free || حلل هذا الهدف"
    assert parse_chat_command(message) == (
        "ask-once", "openrouter meta-llama/model:free || حلل هذا الهدف"
    )
    assert classify_request(message).lane == "command"


def test_tools_catalog_is_a_local_chat_command():
    assert parse_chat_command('/tools') == ('tools', '')
    assert classify_request('/tools').lane == 'command'


def test_successful_call_records_usage_without_prompt_payload():
    class Ledger:
        def __init__(self):
            self.events = []
        def record(self, **event):
            self.events.append(event)
            return event
    ledger = Ledger()
    gateway = FakeGateway()
    router = ConversationModelRouter(
        gateway=gateway,
        registry=ProviderRegistry({}),
        usage_ledger=ledger,
    )
    result = router.generate_once(
        provider="mock", prompt="private prompt", explicitly_approved=False
    )
    assert result["ok"] is True
    assert result["usage_recorded"] is True
    assert len(ledger.events) == 1
    assert "private prompt" not in str(ledger.events[0])
    assert ledger.events[0]["provider"] == "mock"


def test_capabilities_overview_is_a_chat_command():
    assert parse_chat_command("/capabilities") == ("capabilities", "")
    assert classify_request("/capabilities").lane == "command"


@pytest.mark.parametrize(
    ("provider", "environment"),
    [
        ("gemini", {"GEMINI_API_KEY": "test"}),
        ("openai", {"OPENAI_API_KEY": "test"}),
        ("groq", {"GROQ_API_KEY": "test"}),
        ("deepseek", {"DEEPSEEK_API_KEY": "test"}),
        ("anthropic", {"ANTHROPIC_API_KEY": "test"}),
        ("huggingface", {"HF_TOKEN": "test"}),
    ],
)
def test_all_paid_providers_fail_closed_before_network_call(provider, environment):
    gateway = FakeGateway()
    router = ConversationModelRouter(
        gateway=gateway, registry=ProviderRegistry(environment)
    )
    result = router.generate_once(
        provider=provider, prompt="do work", explicitly_approved=True
    )
    assert result["ok"] is False
    assert "مقفل" in result["error"] or "سقف تكلفة" in result["error"]
    assert gateway.calls == []


def test_goal_slash_command_routes_to_cloud_planner_intake():
    assert parse_chat_command("/goal Build a multi-step cloud service") == (
        "goal", "Build a multi-step cloud service"
    )
    assert classify_request("/goal Build a multi-step cloud service").lane == "command"
