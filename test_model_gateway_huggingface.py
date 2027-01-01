import json

from model_gateway import ModelGateway


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return json.dumps({
            "choices": [{"message": {"content": "Hugging Face response"}}],
            "usage": {"prompt_tokens": 15, "completion_tokens": 6, "total_tokens": 21},
        }).encode("utf-8")


def test_huggingface_inference_router_uses_openai_compatible_contract(monkeypatch):
    captured = {}

    class _Opener:
        def open(self, request, timeout):
            captured["url"] = request.full_url
            captured["authorization"] = request.get_header("Authorization")
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return _Response()

    monkeypatch.setattr("urllib.request.build_opener", lambda *handlers: _Opener())
    gateway = object.__new__(ModelGateway)
    gateway.max_response_bytes = 4096

    result = gateway._request_provider(
        provider="huggingface",
        api_key="hf-test-secret",
        prompt="ping",
        system_prompt="You are GeoLink.",
        model_name="meta-llama/Llama-3.3-70B-Instruct",
        temperature=0.2,
        timeout=3.0,
    )

    assert result["ok"] is True
    assert result["text"] == "Hugging Face response"
    assert result["input_tokens"] == 15
    assert result["output_tokens"] == 6
    assert result["total_tokens"] == 21
    assert captured["url"] == "https://router.huggingface.co/v1/chat/completions"
    assert captured["authorization"] == "Bearer hf-test-secret"
    assert "hf-test-secret" not in captured["url"]
    assert captured["body"]["model"] == "meta-llama/Llama-3.3-70B-Instruct"
