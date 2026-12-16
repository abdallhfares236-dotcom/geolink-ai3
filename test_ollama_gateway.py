import json

import pytest

from ollama_gateway import OllamaGateway


class FakeResponse:
    status = 200
    def __init__(self, payload=None):
        self.payload = payload or {
            "model": "llama3.2",
            "message": {"content": "Local model response"},
            "prompt_eval_count": 11,
            "eval_count": 7,
        }
    def read(self, limit):
        return json.dumps(self.payload).encode()[:limit]


class FakeConnection:
    last = None
    def __init__(self, host, port, timeout):
        self.host, self.port, self.timeout = host, port, timeout
        self.request_args = None
        FakeConnection.last = self
    def request(self, *args, **kwargs):
        self.request_args = (args, kwargs)
    def getresponse(self):
        method, path = self.request_args[0][:2]
        if method == "POST" and path == "/api/chat":
            return FakeResponse({
                "model": "llama3.2",
                "message": {"content": "Local model response"},
                "prompt_eval_count": 11,
                "eval_count": 7,
            })
        return FakeResponse({"models": [{"name": "llama3.2"}, {"name": "qwen2.5:latest"}]})
    def close(self):
        pass


def test_ollama_gateway_calls_only_loopback_and_normalizes_usage(monkeypatch):
    import ollama_gateway
    monkeypatch.setattr(ollama_gateway.http.client, "HTTPConnection", FakeConnection)
    gateway = OllamaGateway()
    result = gateway.generate(prompt="hello", system_prompt="trusted")
    assert result["ok"] is True
    assert result["provider"] == "ollama"
    assert result["is_mock"] is False
    assert result["input_tokens"] == 11
    assert result["output_tokens"] == 7
    assert result["total_tokens"] == 18
    assert FakeConnection.last.host == "127.0.0.1"
    assert FakeConnection.last.request_args[0][1] == "/api/chat"


def test_ollama_gateway_inspects_only_local_tags_endpoint(monkeypatch):
    import ollama_gateway
    monkeypatch.setattr(ollama_gateway.http.client, "HTTPConnection", FakeConnection)
    result = OllamaGateway().inspect()
    assert result == {
        "available": True,
        "models": ["llama3.2", "qwen2.5:latest"],
        "model_count": 2,
    }
    assert FakeConnection.last.request_args[0] == ("GET", "/api/tags")
    assert FakeConnection.last.host == "127.0.0.1"


@pytest.mark.parametrize("url", [
    "https://127.0.0.1:11434",
    "http://example.com:11434",
    "http://127.0.0.1:11434/path",
    "http://user:pass@127.0.0.1:11434",
    "http://127.0.0.1:11434?target=example.com",
])
def test_ollama_gateway_rejects_non_loopback_or_ambiguous_endpoint(url):
    with pytest.raises(ValueError):
        OllamaGateway(base_url=url)


def test_ollama_gateway_requires_ollama_provider():
    result = OllamaGateway().generate(prompt="hello", provider="openai")
    assert result["ok"] is False
    assert result["retryable"] is False
