import json

from model_gateway import ModelGateway


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return json.dumps({
            "candidates": [{
                "content": {"parts": [{"text": "OK"}]}
            }]
        }).encode("utf-8")


def test_gemini_api_key_is_sent_in_header_not_url(monkeypatch):
    captured = {}

    class _Opener:
        def open(self, request, timeout):
            captured["url"] = request.full_url
            captured["key_header"] = request.get_header("X-goog-api-key")
            captured["headers"] = dict(request.header_items())
            return _Response()

    monkeypatch.setattr(
        "urllib.request.build_opener",
        lambda *handlers: _Opener(),
    )
    gateway = object.__new__(ModelGateway)
    gateway.max_response_bytes = 4096

    result = gateway._request_provider(
        provider="gemini",
        api_key="sensitive-test-key",
        prompt="ping",
        system_prompt="",
        model_name="gemini-2.5-flash",
        temperature=0.0,
        timeout=3.0,
    )

    assert result["ok"] is True
    assert result["text"] == "OK"
    assert captured["key_header"] == "sensitive-test-key"
    assert "sensitive-test-key" not in captured["url"]
    assert "key=" not in captured["url"]
    assert captured["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-2.5-flash:generateContent"
    )
