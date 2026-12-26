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


class FakeOpener:
    def __init__(self, callback):
        self.callback = callback

    def open(self, request, timeout=25.0):
        return self.callback(request, timeout)


def _patch_urlopen(monkeypatch, callback):
    monkeypatch.setattr(
        urllib.request, "build_opener", lambda *_handlers: FakeOpener(callback)
    )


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

    _patch_urlopen(monkeypatch, fake_urlopen)
    gateway = ModelGateway(default_timeout=5, default_max_retries=3, backoff_base=0)
    result = gateway.generate(
        prompt="ping", provider="gemini", api_key="TEST_KEY", timeout=5
    )

    assert result["ok"] is True
    assert result["text"] == "OK_AFTER_RETRY"
    assert result["attempts"] == 3
    assert calls["count"] == 3


def test_gateway_never_falls_back_across_providers_without_task_approval(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "GROQ_TEST_KEY")
    calls = []

    def fake_urlopen(request, timeout=25.0):
        calls.append(request.full_url)
        _http_503(request)

    _patch_urlopen(monkeypatch, fake_urlopen)
    gateway = ModelGateway(default_timeout=5, default_max_retries=2, backoff_base=0)
    result = gateway.generate(
        prompt="ping", provider="gemini", api_key="GEMINI_TEST_KEY", timeout=5
    )

    assert result["ok"] is False
    assert result["provider"] == "gemini"
    assert "fallback_from" not in result
    assert len(calls) == 2
    assert all("generativelanguage.googleapis.com" in url for url in calls)
    assert not any("api.groq.com" in url for url in calls)



def test_gateway_rejects_provider_redirect_without_contacting_redirect_target(monkeypatch):
    requests = []

    def fake_redirect(request, timeout=25.0):
        requests.append(request.full_url)
        assert request.get_header("Authorization") == "Bearer TEST_PROVIDER_KEY"
        raise urllib.error.HTTPError(
            url=request.full_url,
            code=302,
            msg="Found",
            hdrs={"Location": "https://attacker.example/collect"},
            fp=io.BytesIO(b""),
        )

    _patch_urlopen(monkeypatch, fake_redirect)
    gateway = ModelGateway(default_timeout=5, default_max_retries=3, backoff_base=0)
    result = gateway.generate(
        prompt="ping", provider="openai", api_key="TEST_PROVIDER_KEY", timeout=5
    )

    assert result["ok"] is False
    assert result["status_code"] == 302
    assert result["retryable"] is False
    assert len(requests) == 1
    assert requests[0].startswith("https://api.openai.com/")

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

    _patch_urlopen(monkeypatch, forbidden_urlopen)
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
    _patch_urlopen(
        monkeypatch,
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

    _patch_urlopen(monkeypatch, forbidden_urlopen)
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
    _patch_urlopen(
        monkeypatch,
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
