import pytest

from agent_protocol import AgentMessage, AgentModelTurn
from provider_approval import TrustedProviderApproval
from provider_fallback_gateway import (
    ProviderFallbackAgentGateway,
    ProviderFallbackError,
    ProviderFallbackPlan,
    ProviderRoute,
)
from provider_neutral_agent_gateway import AgentProviderError


def approval():
    return TrustedProviderApproval(
        approval_id="approval-fallback",
        task_id="run-fallback",
        approved_by="operator-1",
        allowed_providers=frozenset({"openai", "anthropic", "openrouter"}),
        allow_paid_calls=True,
        allow_free_calls=True,
        allowed_models=frozenset({"gpt-test", "claude-test", "org/model:free"}),
    )


def test_explicit_fallback_uses_only_approved_routes_and_records_audit():
    plan = ProviderFallbackPlan(
        approval=approval(),
        run_id="run-fallback",
        routes=(
            ProviderRoute("openai", "gpt-test"),
            ProviderRoute("anthropic", "claude-test"),
        ),
        max_attempts=2,
    )
    calls = []
    audit = []

    class Gateway:
        def __init__(self, route):
            self.route = route

        def generate_agent_step(self, messages, tools=None, mode="متكيف"):
            calls.append((self.route.provider, self.route.model))
            if self.route.provider == "openai":
                raise AgentProviderError("temporary outage", retryable=True)
            return AgentModelTurn(content="fallback response", usage={"output_tokens": 3})

    gateway = ProviderFallbackAgentGateway(
        plan=plan,
        gateway_factory=lambda route, _plan: Gateway(route),
        audit_recorder=audit.append,
    )
    turn = gateway.generate_agent_step([AgentMessage(role="user", content="hello")])

    assert calls == [("openai", "gpt-test"), ("anthropic", "claude-test")]
    assert turn.content == "fallback response"
    assert turn.provider_payload["selected_provider"] == "anthropic"
    assert turn.provider_payload["fallback_used"] is True
    assert turn.provider_payload["attempts"] == 2
    assert [item["state"] for item in audit] == [
        "started", "failed", "started", "succeeded"
    ]
    assert audit[1]["retryable"] is True


def test_non_retryable_policy_or_auth_failure_never_falls_back():
    plan = ProviderFallbackPlan(
        approval=approval(),
        run_id="run-fallback",
        routes=(
            ProviderRoute("openai", "gpt-test"),
            ProviderRoute("anthropic", "claude-test"),
        ),
        max_attempts=2,
    )
    calls = []
    audit = []

    class Gateway:
        def generate_agent_step(self, *args, **kwargs):
            calls.append("called")
            raise AgentProviderError("provider approval denied", retryable=False)

    gateway = ProviderFallbackAgentGateway(
        plan=plan,
        gateway_factory=lambda *_: Gateway(),
        audit_recorder=audit.append,
    )
    with pytest.raises(AgentProviderError, match="approval denied"):
        gateway.generate_agent_step([AgentMessage(role="user", content="hello")])
    assert calls == ["called"]
    assert [item["state"] for item in audit] == ["started", "failed"]


def test_fallback_plan_rejects_unapproved_provider_model_or_wrong_task():
    approved = approval()
    with pytest.raises(ValueError, match="outside the task approval"):
        ProviderFallbackPlan(
            approval=approved,
            run_id="run-fallback",
            routes=(ProviderRoute("deepseek", "deepseek-chat"),),
            max_attempts=1,
        )
    with pytest.raises(ValueError, match="task id"):
        ProviderFallbackPlan(
            approval=approved,
            run_id="different-run",
            routes=(ProviderRoute("openai", "gpt-test"),),
            max_attempts=1,
        )


def test_fallback_plan_rejects_duplicate_routes_and_attempt_overrun():
    approved = approval()
    route = ProviderRoute("openai", "gpt-test")
    with pytest.raises(ValueError, match="duplicate"):
        ProviderFallbackPlan(
            approval=approved,
            run_id="run-fallback",
            routes=(route, route),
            max_attempts=2,
        )
    with pytest.raises(ValueError, match="exceeds"):
        ProviderFallbackPlan(
            approval=approved,
            run_id="run-fallback",
            routes=(route,),
            max_attempts=2,
        )


def test_audit_failure_stops_before_provider_call():
    plan = ProviderFallbackPlan(
        approval=approval(),
        run_id="run-fallback",
        routes=(ProviderRoute("openai", "gpt-test"),),
        max_attempts=1,
    )
    calls = []

    def fail_audit(_):
        raise RuntimeError("audit store unavailable")

    gateway = ProviderFallbackAgentGateway(
        plan=plan,
        gateway_factory=lambda *_: calls.append("gateway"),
        audit_recorder=fail_audit,
    )
    with pytest.raises(ProviderFallbackError, match="audit"):
        gateway.generate_agent_step([AgentMessage(role="user", content="hello")])
    assert calls == []


def test_audit_recorder_false_result_stops_before_provider_call():
    plan = ProviderFallbackPlan(
        approval=approval(),
        run_id="run-fallback",
        routes=(ProviderRoute("openai", "gpt-test"),),
        max_attempts=1,
    )
    calls = []
    gateway = ProviderFallbackAgentGateway(
        plan=plan,
        gateway_factory=lambda *_: calls.append("gateway"),
        audit_recorder=lambda _: False,
    )
    with pytest.raises(ProviderFallbackError, match="audit"):
        gateway.generate_agent_step([AgentMessage(role="user", content="hello")])
    assert calls == []
