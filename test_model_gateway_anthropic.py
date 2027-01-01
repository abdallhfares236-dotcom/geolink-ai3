import json

from model_gateway import ModelGateway


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return json.dumps({
            "content": [
                {"type": "thinking", "thinking": "private reasoning block"},
                {"type": "text", "text": "Claude response"},
            ],
            "usage": {"input_tokens": 12, "output_tokens": 7},
        }).encode("utf-8")


def test_anthropic_messages_adapter_uses_native_contract_and_normalizes_usage(monkeypatch):
    captured = {}

    class _Opener:
        def open(self, request, timeout):
            captured["url"] = request.full_url
            captured["api_key"] = request.get_header("X-api-key")
            captured["version"] = request.get_header("Anthropic-version")
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return _Response()

    monkeypatch.setattr(
        "urllib.request.build_opener",
        lambda *handlers: _Opener(),
    )
    gateway = object.__new__(ModelGateway)
    gateway.max_response_bytes = 4096

    result = gateway._request_provider(
        provider="anthropic",
        api_key="anthropic-test-secret",
        prompt="ping",
        system_prompt="You are GeoLink.",
        model_name="claude-sonnet-4-5-20250929",
        temperature=0.2,
        timeout=3.0,
    )

    assert result["ok"] is True
    assert result["text"] == "Claude response"
    assert result["input_tokens"] == 12
    assert result["output_tokens"] == 7
    assert result["total_tokens"] == 19
    assert captured["url"] == "https://api.anthropic.com/v1/messages"
    assert captured["api_key"] == "anthropic-test-secret"
    assert captured["version"] == "2026-10-21"
    assert captured["body"]["max_tokens"] == 1024
    assert captured["body"]["system"] == "You are GeoLink."
    assert "temperature" not in captured["body"]
    assert "private reasoning block" not in result["text"]
