"""Regression coverage for explicit, task-scoped provider routing."""
from ai_task_protocol import TaskRequest
from model_gateway import ModelGateway
from model_task_adapter import create_model_task_handler
from provider_approval import TrustedProviderApproval
from provider_registry import ProviderRegistry


class RecordingGateway:
    def __init__(self):
        self.calls = []

    def generate(self, **kwargs):
        self.calls.append(kwargs)
        return {"ok": True, "text": "provider response", "provider": "gemini",
                "model": "test-model", "is_mock": False}


def test_gemini_retryable_failure_does_not_silently_switch_to_groq(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    gateway = ModelGateway(default_max_retries=1)
    calls = []

    def failed_request(**kwargs):
        calls.append(kwargs["provider"])
        return {"ok": False, "error": "temporary failure", "retryable": True}

    gateway._request_provider = failed_request
    result = gateway.generate(prompt="test", provider="gemini", max_retries=1)

    assert calls == ["gemini"]
    assert result["ok"] is False
    assert result["provider"] == "gemini"
    assert result["retryable"] is True
    assert "fallback_from" not in result


def test_task_adapter_calls_only_the_approved_provider_gateway():
    default_gateway = RecordingGateway()
    gemini_gateway = RecordingGateway()
    groq_gateway = RecordingGateway()
    approval = TrustedProviderApproval(
        "approval-routing-1", "task-routing-1", "test-policy",
        frozenset({"gemini"}), False,
    )
    handler = create_model_task_handler(
        default_gateway,
        trusted_approval=approval,
        provider_registry=ProviderRegistry(environ={"GEMINI_API_KEY": "configured"}),
        provider_gateways={"gemini": gemini_gateway, "groq": groq_gateway},
    )
    request = TaskRequest(
        task_id="task-routing-1", task_type="research.web",
        objective="Verify provider routing", preferred_provider="gemini",
    )

    result = handler({"task_request": request.to_dict()}, context=None)

    assert result["status"] == "completed"
    assert len(gemini_gateway.calls) == 1
    assert gemini_gateway.calls[0]["provider"] == "gemini"
    assert default_gateway.calls == []
    assert groq_gateway.calls == []
