"""Provider retry regression tests; no cross-provider fallback is implicit."""
from model_gateway import ModelGateway


def test_retryable_503_retries_only_the_explicit_provider(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "placeholder-groq-key")
    gateway = ModelGateway(default_max_retries=3, backoff_base=0)
    providers = []
    attempts = {"count": 0}

    def unavailable(**kwargs):
        providers.append(kwargs["provider"])
        attempts["count"] += 1
        if attempts["count"] == 3:
            return {"ok": True, "text": "recovered", "provider": "gemini", "model": "test", "is_mock": False}
        return {"ok": False, "error": "HTTP 503", "status_code": 503, "retryable": True}

    monkeypatch.setattr(gateway, "_request_provider", unavailable)
    result = gateway.generate(prompt="ping", provider="gemini", api_key="placeholder-gemini-key")

    assert result["ok"] is True
    assert result["provider"] == "gemini"
    assert result["attempts"] == 3
    assert providers == ["gemini", "gemini", "gemini"]


def test_exhausted_gemini_503_does_not_call_groq_even_if_configured(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "placeholder-groq-key")
    gateway = ModelGateway(default_max_retries=2, backoff_base=0)
    providers = []

    def unavailable(**kwargs):
        providers.append(kwargs["provider"])
        return {"ok": False, "error": "HTTP 503", "status_code": 503, "retryable": True}

    monkeypatch.setattr(gateway, "_request_provider", unavailable)
    result = gateway.generate(prompt="ping", provider="gemini", api_key="placeholder-gemini-key")

    assert result["ok"] is False
    assert result["provider"] == "gemini"
    assert result["retryable"] is True
    assert providers == ["gemini", "gemini"]
    assert "fallback_from" not in result
