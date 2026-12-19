from __future__ import annotations

import json
import urllib.request

from model_gateway import ModelGateway
from provider_registry import ProviderRegistry


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self, size=-1):
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_anthropic_messages_transport_and_usage(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")
    captured = {}

    def fake_urlopen(request, timeout=25.0):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return FakeResponse({
            "content": [{"type": "text", "text": "Anthropic response"}],
            "usage": {"input_tokens": 11, "output_tokens": 7},
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = ModelGateway().generate(
        provider="anthropic", model_name="claude-3-5-haiku-latest",
        prompt="hello", system_prompt="be precise", max_retries=1,
    )

    assert result["ok"] is True
    assert result["text"] == "Anthropic response"
    assert result["input_tokens"] == 11
    assert result["output_tokens"] == 7
    assert captured["url"] == "https://api.anthropic.com/v1/messages"
    assert captured["headers"]["X-api-key"] == "test-anthropic-key"
    assert captured["headers"]["Anthropic-version"] == "2023-06-01"
    assert captured["body"]["system"] == "be precise"


def test_huggingface_router_uses_openai_compatible_transport(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "test-hf-token")
    captured = {}

    def fake_urlopen(request, timeout=25.0):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return FakeResponse({
            "choices": [{"message": {"content": "Hugging Face response"}}],
            "usage": {"prompt_tokens": 13, "completion_tokens": 5, "total_tokens": 18},
        })

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = ModelGateway().generate(
        provider="huggingface", model_name="meta-llama/Llama-3.1-8B-Instruct",
        prompt="hello", max_retries=1,
    )

    assert result["ok"] is True
    assert result["text"] == "Hugging Face response"
    assert result["total_tokens"] == 18
    assert captured["url"] == "https://router.huggingface.co/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer test-hf-token"


def test_new_providers_are_registered_as_paid_and_require_credentials():
    registry = ProviderRegistry({})
    assert registry.get("anthropic").billing_mode == "paid"
    assert registry.get("huggingface").billing_mode == "paid"
    assert registry.is_configured("anthropic") is False
    assert registry.is_configured("huggingface") is False
