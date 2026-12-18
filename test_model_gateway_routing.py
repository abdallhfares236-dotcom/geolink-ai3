"""Provider routing tests use an injected fake transport and never perform inference."""
from model_gateway import ModelGateway


def test_gemini_failure_never_falls_back_to_unapproved_groq(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "configured-gemini-test")
    monkeypatch.setenv("GROQ_API_KEY", "configured-groq-test")
    gateway = ModelGateway(default_max_retries=1)
    calls = []

    def fake_request(**kwargs):
        calls.append(kwargs["provider"])
        return {"ok": False, "error": "simulated unavailable provider",
                "retryable": True, "status_code": 503}

    gateway._request_provider = fake_request
    result = gateway.generate(
        prompt="test only", provider="gemini", model_name="gemini-2.5-flash",
        max_retries=1,
    )
    assert result["ok"] is False
    assert calls == ["gemini"]


def test_openrouter_rejects_non_free_model_before_transport(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "configured-openrouter-test")
    gateway = ModelGateway()
    calls = []
    gateway._request_provider = lambda **kwargs: calls.append(kwargs) or {
        "ok": True, "text": "unexpected",
    }
    result = gateway.generate(
        prompt="test only", provider="openrouter",
        model_name="openai/gpt-oss-20b",
    )
    assert result["ok"] is False
    assert result["attempts"] == 0
    assert calls == []


def test_openrouter_routes_only_the_explicit_free_model(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "configured-openrouter-test")
    gateway = ModelGateway()
    calls = []

    def fake_request(**kwargs):
        calls.append(kwargs)
        return {
            "ok": True, "text": "fake free route result",
            "provider": kwargs["provider"], "model": kwargs["model_name"],
            "is_mock": False,
        }

    gateway._request_provider = fake_request
    result = gateway.generate(
        prompt="test only", provider="openrouter",
        model_name="openai/gpt-oss-20b:free", max_retries=1,
    )
    assert result["ok"] is True
    assert calls[0]["provider"] == "openrouter"
    assert calls[0]["model_name"] == "openai/gpt-oss-20b:free"



def test_openrouter_missing_credential_fails_instead_of_mocking(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    gateway = ModelGateway()
    calls = []
    gateway._request_provider = lambda **kwargs: calls.append(kwargs) or {
        "ok": True, "text": "unexpected",
    }
    result = gateway.generate(
        prompt="test only", provider="openrouter",
        model_name="openai/gpt-oss-20b:free",
    )
    assert result["ok"] is False
    assert "is_mock" not in result
    assert result["attempts"] == 0
    assert calls == []
