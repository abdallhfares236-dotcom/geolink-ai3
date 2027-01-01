import pytest

from agent_gateway_factory import create_governed_provider_agent_gateway
from agent_protocol import AgentMessage
from provider_neutral_agent_gateway import AgentProviderError
from provider_approval import TrustedProviderApproval


def test_factory_creates_only_exactly_approved_free_provider_gateway():
    approval = TrustedProviderApproval(
        approval_id="approval-free",
        task_id="run-1",
        approved_by="operator-1",
        allowed_providers=frozenset({"openrouter"}),
        allow_free_calls=True,
        allowed_models=frozenset({"org/model:free"}),
    )
    gateway = create_governed_provider_agent_gateway(
        "openrouter", "org/model:free", approval=approval, run_id="run-1", usage_recorder=lambda **_: True,
        environ={"OPENROUTER_API_KEY": "test-key"},
        transport=lambda **_: {"choices": [{"message": {"content": "approved free route"}}]},
    )
    turn = gateway.generate_agent_step([AgentMessage(role="user", content="hello")])
    assert turn.content == "approved free route"


def test_factory_rejects_paid_gateway_without_trusted_budget_guard():
    approval = TrustedProviderApproval(
        approval_id="approval-paid",
        task_id="run-1",
        approved_by="operator-1",
        allowed_providers=frozenset({"anthropic"}),
        allow_paid_calls=True,
        allowed_models=frozenset({"claude-sonnet-4-5-20250929"}),
    )
    with pytest.raises(AgentProviderError, match="trusted AgentInferenceBudgetGuard"):
        create_governed_provider_agent_gateway(
            "anthropic", "claude-sonnet-4-5-20250929",
            approval=approval, run_id="run-1", usage_recorder=lambda **_: True,
            environ={"ANTHROPIC_API_KEY": "test-key"},
        )


def test_factory_rejects_cross_task_approval():
    approval = TrustedProviderApproval(
        approval_id="approval-other",
        task_id="another-run",
        approved_by="operator-1",
        allowed_providers=frozenset({"openrouter"}),
        allow_free_calls=True,
        allowed_models=frozenset({"org/model:free"}),
    )
    with pytest.raises(AgentProviderError, match="does not match"):
        create_governed_provider_agent_gateway(
            "openrouter", "org/model:free", approval=approval, run_id="run-1", usage_recorder=lambda **_: True,
            environ={"OPENROUTER_API_KEY": "test-key"},
        )
