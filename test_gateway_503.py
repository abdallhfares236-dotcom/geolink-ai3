import io
import json
import os
import time
import urllib.error
from unittest.mock import patch

from model_gateway import ModelGateway, _NoRedirectHandler

gw = ModelGateway(default_timeout=25.0, default_max_retries=3, backoff_base=0.1)


def _fake_opener(handlers, callback):
    assert any(isinstance(handler, _NoRedirectHandler) for handler in handlers)

    class FakeOpener:
        def open(self, request, timeout=25.0):
            return callback(request, timeout)

    return FakeOpener()

# 1. اختبار إعادة المحاولة عند HTTP 503 ثم النجاح في المحاولة الثالثة
call_counter = {"n": 0}


def fake_urlopen_retry(req, timeout=25.0):
    call_counter["n"] += 1
    if call_counter["n"] < 3:
        raise urllib.error.HTTPError(
            url=req.full_url,
            code=503,
            msg="Service Unavailable",
            hdrs={},
            fp=io.BytesIO(b'{"error":{"code":503,"message":"UNAVAILABLE"}}'),
        )

    class FakeResp:
        def read(self):
            return json.dumps(
                {"candidates": [{"content": {"parts": [{"text": "OK_AFTER_RETRY"}]}}]}
            ).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    return FakeResp()


with patch("urllib.request.build_opener", side_effect=lambda *handlers: _fake_opener(handlers, fake_urlopen_retry)):
    out = gw.generate(prompt="ping", provider="gemini", api_key="TEST_KEY", timeout=25.0)
    assert out["ok"] is True and out["text"] == "OK_AFTER_RETRY" and out["attempts"] == 3

# 2. Verify a Gemini failure does not invoke an unapproved Groq fallback.
fallback_attempts = []

def fake_urlopen_fallback(req, timeout=25.0):
    fallback_attempts.append(req.full_url)
    if "generativelanguage.googleapis.com" in req.full_url:
        raise urllib.error.HTTPError(
            url=req.full_url,
            code=503,
            msg="Service Unavailable",
            hdrs={},
            fp=io.BytesIO(
                b'{"error":{"code":503,"message":"This model is currently experiencing high demand."}}'
            ),
        )

    class FakeGroqResp:
        def read(self):
            return json.dumps(
                {"choices": [{"message": {"content": "OK_FROM_GROQ_FALLBACK"}}]}
            ).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    return FakeGroqResp()


with patch.dict(os.environ, {"GROQ_API_KEY": "GROQ_TEST_KEY"}, clear=False):
    with patch("urllib.request.build_opener", side_effect=lambda *handlers: _fake_opener(handlers, fake_urlopen_fallback)):
        out_fb = gw.generate(
            prompt="ping", provider="gemini", api_key="GEMINI_TEST_KEY", timeout=25.0
        )
        assert out_fb["ok"] is False
        assert out_fb["provider"] == "gemini"
        assert len(fallback_attempts) == 3
        assert all("generativelanguage.googleapis.com" in url for url in fallback_attempts)

print("ALL GATEWAY TESTS PASSED SUCCESSFULLY")


def test_gateway_retry_and_no_cross_provider_fallback_smoke() -> None:
    assert gw is not None
    assert call_counter["n"] == 3
    assert out["ok"] is True
    assert out_fb["ok"] is False
    assert out_fb["provider"] == "gemini"
