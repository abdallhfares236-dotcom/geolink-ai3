import pytest

from agent_protocol import AgentMessage, AgentToolCall, AgentToolSpec
from agent_inference_budget_guard import AgentInferenceBudgetGuard
from provider_approval import TrustedProviderApproval
from provider_neutral_agent_gateway import AgentProviderError, ProviderNeutralAgentGateway
from provider_registry import ProviderRegistry


class FakeLedger:
    def __init__(self):
        self.reservations = {}
        self.settlements = []
        self.releases = []

    def configure_budget(self, **kwargs):
        return {}

    def reserve(self, *, reservation_id, task_id, scopes, amount_minor, currency, quote_ref):
        record = {
            "reservation_id": reservation_id,
            "task_id": task_id,
            "scopes": scopes,
            "amount_minor": amount_minor,
            "currency": currency,
            "quote_ref": quote_ref,
            "state": "reserved",
        }
        self.reservations[reservation_id] = record
        return record

    def settle(self, reservation_id, *, actual_minor, settlement_ref):
        self.settlements.append((reservation_id, actual_minor, settlement_ref))
        self.reservations[reservation_id]["state"] = "settled"
        return self.reservations[reservation_id]

    def release(self, reservation_id, *, reason_code):
        self.releases.append((reservation_id, reason_code))
        self.reservations[reservation_id]["state"] = "released"
        return self.reservations[reservation_id]

    def summary(self):
        return {"count": len(self.reservations)}


def tool_spec():
    return AgentToolSpec(
        "workspace.read",
        "Read a workspace file",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
    )


def paid_approval(provider="openai", model="gpt-test"):
    return TrustedProviderApproval(
        approval_id="approval-1",
        task_id="run-1",
        approved_by="operator-1",
        allowed_providers=frozenset({provider}),
        allow_paid_calls=True,
        allowed_models=frozenset({model}),
    )


def make_guard(approval, provider="openai", model="gpt-test", ledger=None):
    ledger = ledger or FakeLedger()
    guard = AgentInferenceBudgetGuard(
        ledger=ledger,
        provider_registry=ProviderRegistry(environ={
            "OPENAI_API_KEY": "test-key",
            "ANTHROPIC_API_KEY": "test-key",
            "GROQ_API_KEY": "test-key",
            "DEEPSEEK_API_KEY": "test-key",
            "HF_TOKEN": "test-key",
        }),
        approval=approval,
        project_id="project-1",
        run_id="run-1",
        quote_resolver=lambda *_: {
            "amount_minor": 25,
            "currency": "USD",
            "quote_ref": "quote-1",
        },
        settlement_resolver=lambda *_: {
            "actual_minor": 7,
            "settlement_ref": "settlement-1",
        },
    )
    return guard, ledger


def test_openai_tool_proposal_uses_exact_approval_and_budget_guard():
    approval = paid_approval()
    guard, ledger = make_guard(approval)
    captured = {}

    def transport(**kwargs):
        captured.update(kwargs)
        return {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {
                    "content": "",
                    "tool_calls": [{
                        "id": "call_123",
                        "function": {
                            "name": "workspace.read",
                            "arguments": '{"path":"docs/README.md"}',
                        },
                    }],
                },
            }],
            "usage": {"prompt_tokens": 17, "completion_tokens": 5, "total_tokens": 22},
        }

    usage_events = []
    gateway = ProviderNeutralAgentGateway(
        "openai", "gpt-test", approval=approval, run_id="run-1",
        usage_recorder=lambda **event: usage_events.append(event),
        budget_guard=guard, api_key="test-key", transport=transport,
        environ={"OPENAI_API_KEY": "test-key"},
    )
    turn = gateway.generate_agent_step(
        [AgentMessage(role="user", content="read docs")], tools=[tool_spec()]
    )

    assert turn.tool_calls == (
        AgentToolCall("call_123", "workspace.read", {"path": "docs/README.md"}),
    )
    assert turn.usage == {"input_tokens": 17, "output_tokens": 5, "total_tokens": 22}
    assert captured["url"] == "https://api.openai.com/v1/chat/completions"
    assert captured["body"]["tools"][0]["function"]["name"] == "workspace.read"
    assert len(ledger.reservations) == 1
    assert len(ledger.settlements) == 1
    assert not ledger.releases
    assert len(usage_events) == 1
    assert usage_events[0]["task_id"] == "run-1"
    assert usage_events[0]["provider"] == "openai"
    assert usage_events[0]["model"] == "gpt-test"
    assert usage_events[0]["input_tokens"] == 17
    assert usage_events[0]["output_tokens"] == 5
    assert usage_events[0]["total_tokens"] == 22
    assert usage_events[0]["is_mock"] is False
    assert usage_events[0]["event_id"].startswith("agent-usage-")


def test_anthropic_tool_use_history_and_usage_are_normalized():
    approval = paid_approval("anthropic", "claude-test")
    guard, ledger = make_guard(approval, "anthropic", "claude-test")
    captured = {}

    def transport(**kwargs):
        captured.update(kwargs)
        return {
            "content": [
                {"type": "thinking", "thinking": "not user-facing text"},
                {"type": "text", "text": "Inspecting."},
                {
                    "type": "tool_use",
                    "id": "toolu_123",
                    "name": "workspace.read",
                    "input": {"path": "README.md"},
                },
            ],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 9, "output_tokens": 4},
        }

    gateway = ProviderNeutralAgentGateway(
        "anthropic", "claude-test", approval=approval, run_id="run-1", usage_recorder=lambda **_: True,
        budget_guard=guard, api_key="test-key", transport=transport,
        environ={"ANTHROPIC_API_KEY": "test-key"},
    )
    turn = gateway.generate_agent_step(
        [
            AgentMessage(role="user", content="read"),
            AgentMessage(
                role="assistant",
                tool_calls=(AgentToolCall("toolu_prev", "workspace.read", {"path": "old.txt"}),),
            ),
            AgentMessage(
                role="tool", content='{"ok":true}', tool_call_id="toolu_prev",
                name="workspace.read",
            ),
        ],
        tools=[tool_spec()],
    )

    assert turn.content == "Inspecting."
    assert turn.tool_calls[0].id == "toolu_123"
    assert turn.usage == {"input_tokens": 9, "output_tokens": 4, "total_tokens": 13}
    assert captured["url"] == "https://api.anthropic.com/v1/messages"
    assert captured["headers"]["anthropic-version"] == "2026-10-21"
    assert captured["body"]["messages"][-1]["content"][0]["type"] == "tool_result"
    assert "not user-facing text" not in turn.content
    assert len(ledger.settlements) == 1


def test_openrouter_free_requires_exact_trusted_approval():
    approval = TrustedProviderApproval(
        approval_id="approval-free",
        task_id="run-1",
        approved_by="operator-1",
        allowed_providers=frozenset({"openrouter"}),
        allow_free_calls=True,
        allowed_models=frozenset({"org/model:free"}),
    )
    gateway = ProviderNeutralAgentGateway(
        "openrouter", "org/model:free", approval=approval, run_id="run-1", usage_recorder=lambda **_: True,
        transport=lambda **_: {
            "choices": [{"message": {"content": "free response"}}],
        },
        environ={"OPENROUTER_API_KEY": "test-key"},
    )
    turn = gateway.generate_agent_step([AgentMessage(role="user", content="hello")])
    assert turn.content == "free response"


def test_paid_inference_fails_closed_without_trusted_budget_guard():
    approval = paid_approval()
    with pytest.raises(AgentProviderError, match="trusted AgentInferenceBudgetGuard"):
        ProviderNeutralAgentGateway(
            "openai", "gpt-test", approval=approval, run_id="run-1", usage_recorder=lambda **_: True,
            api_key="test-key", environ={"OPENAI_API_KEY": "test-key"},
        )


def test_provider_model_and_run_must_match_trusted_approval():
    approval = paid_approval()
    with pytest.raises(AgentProviderError, match="exact task approval"):
        ProviderNeutralAgentGateway(
            "openai", "other-model", approval=approval, run_id="run-1", usage_recorder=lambda **_: True,
            budget_guard=make_guard(approval)[0], api_key="test-key",
            environ={"OPENAI_API_KEY": "test-key"},
        )
    with pytest.raises(AgentProviderError, match="does not match"):
        ProviderNeutralAgentGateway(
            "openai", "gpt-test", approval=approval, run_id="other-run",
            budget_guard=make_guard(approval)[0], api_key="test-key",
            environ={"OPENAI_API_KEY": "test-key"},
        )


def test_failed_transport_releases_reservation_before_response():
    approval = paid_approval()
    guard, ledger = make_guard(approval)

    def fail(**_):
        raise AgentProviderError("transport blocked")

    gateway = ProviderNeutralAgentGateway(
        "openai", "gpt-test", approval=approval, run_id="run-1", usage_recorder=lambda **_: True,
        budget_guard=guard, api_key="test-key", transport=fail,
        environ={"OPENAI_API_KEY": "test-key"},
    )
    with pytest.raises(AgentProviderError):
        gateway.generate_agent_step([AgentMessage(role="user", content="hello")])
    assert len(ledger.reservations) == 1
    assert len(ledger.releases) == 1
    assert not ledger.settlements


def test_settlement_failure_retains_reservation_for_reconciliation():
    approval = paid_approval()
    ledger = FakeLedger()
    guard, _ = make_guard(approval, ledger=ledger)

    def fail_settlement(*_):
        raise RuntimeError("settlement unavailable")

    guard.settlement_resolver = fail_settlement
    gateway = ProviderNeutralAgentGateway(
        "openai", "gpt-test", approval=approval, run_id="run-1", usage_recorder=lambda **_: True,
        budget_guard=guard, api_key="test-key",
        transport=lambda **_: {"choices": [{"message": {"content": "billable result"}}]},
        environ={"OPENAI_API_KEY": "test-key"},
    )
    with pytest.raises(AgentProviderError, match="retained for reconciliation"):
        gateway.generate_agent_step([AgentMessage(role="user", content="hello")])
    assert len(ledger.reservations) == 1
    assert not ledger.releases


def test_undeclared_tool_proposal_is_rejected_and_reservation_retained():
    approval = paid_approval()
    guard, ledger = make_guard(approval)
    gateway = ProviderNeutralAgentGateway(
        "openai", "gpt-test", approval=approval, run_id="run-1", usage_recorder=lambda **_: True,
        budget_guard=guard, api_key="test-key",
        transport=lambda **_: {
            "choices": [{
                "message": {
                    "tool_calls": [{
                        "id": "call_unknown",
                        "function": {"name": "admin.delete", "arguments": "{}"},
                    }],
                },
            }],
        },
        environ={"OPENAI_API_KEY": "test-key"},
    )
    with pytest.raises(AgentProviderError, match="not declared"):
        gateway.generate_agent_step(
            [AgentMessage(role="user", content="hello")], tools=[tool_spec()]
        )
    assert len(ledger.reservations) == 1
    assert not ledger.releases


def test_http_error_response_retains_paid_reservation_for_reconciliation():
    approval = paid_approval()
    guard, ledger = make_guard(approval)
    usage_events = []

    def provider_rate_limited(**_):
        raise AgentProviderError(
            "provider returned HTTP 429",
            retryable=True,
            response_received=True,
            status_code=429,
        )

    gateway = ProviderNeutralAgentGateway(
        "openai", "gpt-test", approval=approval, run_id="run-1",
        usage_recorder=lambda **event: usage_events.append(event),
        budget_guard=guard, api_key="test-key", transport=provider_rate_limited,
        environ={"OPENAI_API_KEY": "test-key"},
    )
    with pytest.raises(AgentProviderError) as caught:
        gateway.generate_agent_step([AgentMessage(role="user", content="hello")])
    assert caught.value.retryable is True
    assert caught.value.status_code == 429
    assert len(ledger.reservations) == 1
    assert not ledger.releases
    assert not ledger.settlements
    assert len(usage_events) == 1
    assert usage_events[0]["input_tokens"] is None
    assert usage_events[0]["output_tokens"] is None
    assert usage_events[0]["task_id"] == "run-1"


def test_response_read_timeout_after_headers_retains_paid_reservation(monkeypatch):
    approval = paid_approval()
    guard, ledger = make_guard(approval)

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size=-1):
            raise TimeoutError("socket read timed out")

    class _Opener:
        def open(self, request, timeout):
            return _Response()

    monkeypatch.setattr("urllib.request.build_opener", lambda *handlers: _Opener())
    gateway = ProviderNeutralAgentGateway(
        "openai", "gpt-test", approval=approval, run_id="run-1", usage_recorder=lambda **_: True,
        budget_guard=guard, api_key="test-key",
        environ={"OPENAI_API_KEY": "test-key"},
    )
    with pytest.raises(AgentProviderError) as caught:
        gateway.generate_agent_step([AgentMessage(role="user", content="hello")])
    assert caught.value.response_received is True
    assert caught.value.retryable is True
    assert len(ledger.reservations) == 1
    assert not ledger.releases


def test_usage_ledger_failure_blocks_agent_turn_after_billable_response():
    approval = paid_approval()
    guard, ledger = make_guard(approval)
    gateway = ProviderNeutralAgentGateway(
        "openai", "gpt-test", approval=approval, run_id="run-1",
        usage_recorder=lambda **_: False,
        budget_guard=guard, api_key="test-key",
        transport=lambda **_: {
            "choices": [{"message": {"content": "model output"}}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
        },
        environ={"OPENAI_API_KEY": "test-key"},
    )
    with pytest.raises(AgentProviderError, match="usage could not be persisted"):
        gateway.generate_agent_step([AgentMessage(role="user", content="hello")])
    assert len(ledger.reservations) == 1
    assert len(ledger.settlements) == 1
    assert not ledger.releases
