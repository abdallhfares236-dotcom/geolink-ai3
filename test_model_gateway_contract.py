from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

from model_gateway import ModelGateway


class FakeResponse:
    def __init__(self, payload: dict):
        self.payload = payload

    def read(self, size: int = -1) -> bytes:
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_503(request):
    raise urllib.error.HTTPError(
        url=request.full_url,
        code=503,
        msg="Service Unavailable",
        hdrs={},
        fp=io.BytesIO(b'{"error":{"code":503}}'),
    )


def test_gateway_retries_transient_503(monkeypatch):
    calls = {"count": 0}

    def fake_urlopen(request, timeout=25.0):
        calls["count"] += 1
        if calls["count"] < 3:
            _http_503(request)
        return FakeResponse(
            {"candidates": [{"content": {"parts": [{"text": "OK_AFTER_RETRY"}]}}]}
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    gateway = ModelGateway(default_timeout=5, default_max_retries=3, backoff_base=0)
    result = gateway.generate(
        prompt="ping", provider="gemini", api_key="TEST_KEY", timeout=5
    )

    assert result["ok"] is True
    assert result["text"] == "OK_AFTER_RETRY"
    assert result["attempts"] == 3
    assert calls["count"] == 3


def test_gateway_does_not_fall_back_from_gemini_to_groq(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "GROQ_TEST_KEY")
    requested_hosts = []

    def fake_urlopen(request, timeout=25.0):
        requested_hosts.append(request.full_url)
        _http_503(request)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    gateway = ModelGateway(default_timeout=5, default_max_retries=2, backoff_base=0)
    result = gateway.generate(
        prompt="ping", provider="gemini", api_key="GEMINI_TEST_KEY", timeout=5
    )

    assert result["ok"] is False
    assert result["provider"] == "gemini"
    assert result["attempts"] == 2
    assert len(requested_hosts) == 2
    assert all("generativelanguage.googleapis.com" in url for url in requested_hosts)
    assert "fallback_from" not in result


def test_gateway_uses_mock_without_credentials(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    result = ModelGateway().generate(prompt="offline test", provider="gemini")

    assert result["ok"] is True
    assert result["is_mock"] is True
    assert result["attempts"] == 0
    assert "offline test" in result["text"]


def test_gateway_rejects_noncanonical_base_url_without_network(monkeypatch):
    calls = {"count": 0}

    def forbidden_urlopen(*args, **kwargs):
        calls["count"] += 1
        raise AssertionError("network must not be called for an untrusted base_url")

    monkeypatch.setattr(urllib.request, "urlopen", forbidden_urlopen)
    result = ModelGateway().generate(
        prompt="ping",
        provider="gemini",
        api_key="TEST_KEY",
        base_url="https://example.com",
    )

    assert result["ok"] is False
    assert "base_url" in result["error"]
    assert calls["count"] == 0


def test_gateway_accepts_only_canonical_provider_origin(monkeypatch):
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=25.0: FakeResponse(
            {"candidates": [{"content": {"parts": [{"text": "SAFE"}]}}]}
        ),
    )
    result = ModelGateway().generate(
        prompt="ping",
        provider="gemini",
        api_key="TEST_KEY",
        base_url="https://generativelanguage.googleapis.com/",
    )

    assert result["ok"] is True
    assert result["text"] == "SAFE"


def test_gateway_rejects_invalid_request_contract_without_network(monkeypatch):
    calls = {"count": 0}

    def forbidden_urlopen(*args, **kwargs):
        calls["count"] += 1
        raise AssertionError("invalid requests must be rejected before network access")

    monkeypatch.setattr(urllib.request, "urlopen", forbidden_urlopen)
    gateway = ModelGateway()
    invalid_calls = [
        {"prompt": ""},
        {"prompt": "ping", "provider": None},
        {"prompt": "ping", "temperature": float("nan")},
        {"prompt": "ping", "temperature": True},
        {"prompt": "ping", "timeout": float("inf")},
        {"prompt": "ping", "max_retries": 0},
        {"prompt": "ping", "max_retries": True},
        {"prompt": "ping", "model_name": "  "},
        {"prompt": "ping", "system_prompt": []},
    ]

    for kwargs in invalid_calls:
        result = gateway.generate(**kwargs)
        assert result["ok"] is False
        assert result["attempts"] == 0
        assert result["retryable"] is False

    assert calls["count"] == 0


def test_gateway_clamps_valid_numeric_ranges(monkeypatch):
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=25.0: FakeResponse(
            {"candidates": [{"content": {"parts": [{"text": "VALID"}]}}]}
        ),
    )
    gateway = ModelGateway(default_timeout=5, backoff_base=0)
    result = gateway.generate(
        prompt="ping", provider="gemini", api_key="TEST_KEY",
        temperature=2.5, timeout=100, max_retries=1,
    )

    assert result["ok"] is True
    assert result["text"] == "VALID"
    assert result["attempts"] == 1


def test_gateway_supports_native_anthropic_messages_api(monkeypatch):
    seen = []
    def fake_urlopen(request, timeout=25.0):
        seen.append((request.full_url, request.headers, json.loads(request.data.decode())))
        return FakeResponse({"content": [{"type": "text", "text": "Claude gateway"}],
                             "usage": {"input_tokens": 10, "output_tokens": 5}})
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = ModelGateway().generate(prompt="hello", provider="anthropic",
                                     api_key="test-key", model_name="claude-haiku-4-5-20251001")
    assert result["ok"] is True
    assert result["text"] == "Claude gateway"
    assert result["input_tokens"] == 10
    assert seen[0][0] == "https://api.anthropic.com/v1/messages"
    assert any(key.lower() == "x-api-key" for key in seen[0][1])


def test_gateway_requires_pinned_huggingface_provider(monkeypatch):
    calls = []
    def fake_urlopen(request, timeout=25.0):
        calls.append(request.full_url)
        return FakeResponse({"choices": [{"message": {"content": "HF gateway"}}]})
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    gateway = ModelGateway()
    denied = gateway.generate(prompt="hello", provider="huggingface", api_key="hf-test")
    assert denied["ok"] is False
    assert calls == []
    result = gateway.generate(
        prompt="hello", provider="huggingface", api_key="hf-test",
        model_name="deepseek-ai/DeepSeek-V4.1-Flash:novita",
    )
    assert result["ok"] is True
    assert result["text"] == "HF gateway"
    assert calls == ["https://router.huggingface.co/v1/chat/completions"]

 
def test_openrouter_requires_explicit_free_model_before_network(monkeypatch):
    calls = []
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    def fake_urlopen(request, timeout=25.0):
        calls.append(request)
        return FakeResponse({"choices": [{"message": {"content": "free route"}}]})
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    gateway = ModelGateway(default_max_retries=1, backoff_base=0)
    for model in (None, "openai/gpt-4o", "openrouter/auto", "example/model:paid"):
        result = gateway.generate(prompt="test", provider="openrouter", model_name=model)
        assert result["ok"] is False
        assert result["attempts"] == 0
    assert calls == []
    result = gateway.generate(prompt="test", provider="openrouter",
        model_name="meta-llama/llama-3.3-8b-instruct:free")
    assert result["ok"] is True
    assert result["provider"] == "openrouter"
    assert result["model"].endswith(":free")
    assert calls[0].full_url == "https://openrouter.ai/api/v1/chat/completions"
