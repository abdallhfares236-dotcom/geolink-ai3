"""Small A2A Agent Card discovery and task client with explicit trust boundaries."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class A2AError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise A2AError("a2a.redirect_rejected")


class A2AClient:
    def __init__(self, base_url: str, *, bearer_token: str | None = None,
                 timeout: float = 10.0, max_response_bytes: int = 1_000_000):
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme != "https" and not (
            parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        ):
            raise A2AError("a2a.insecure_endpoint")
        if not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            raise A2AError("a2a.invalid_endpoint")
        self.base_url = base_url.rstrip("/")
        if bearer_token is not None and (not isinstance(bearer_token, str) or "\r" in bearer_token or "\n" in bearer_token):
            raise A2AError("a2a.invalid_bearer_token")
        self.bearer_token = bearer_token
        self.timeout = max(0.2, min(float(timeout), 30.0))
        self.max_response_bytes = max(1024, min(int(max_response_bytes), 4_000_000))
        self._opener = urllib.request.build_opener(_NoRedirect())
        self.agent_card: dict[str, Any] | None = None

    def _request(self, url: str, *, method: str = "GET",
                 payload: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {"Accept": "application/json"}
        data = None
        if self.bearer_token:
            headers["Authorization"] = "Bearer " + self.bearer_token
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            if len(data) > 256_000:
                raise A2AError("a2a.request_too_large")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=self.timeout) as response:
                raw = response.read(self.max_response_bytes + 1)
            if len(raw) > self.max_response_bytes:
                raise A2AError("a2a.response_too_large")
            result = json.loads(raw.decode("utf-8"))
        except A2AError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError):
            raise A2AError("a2a.transport_failed") from None
        if not isinstance(result, dict) or "error" in result:
            raise A2AError("a2a.invalid_response")
        return result

    def discover(self) -> dict[str, Any]:
        card = self._request(self.base_url + "/.well-known/agent-card.json")
        if not isinstance(card.get("name"), str) or not isinstance(card.get("url"), str):
            raise A2AError("a2a.invalid_agent_card")
        endpoint = urllib.parse.urlsplit(card["url"])
        origin = urllib.parse.urlsplit(self.base_url)
        if endpoint.scheme != origin.scheme or endpoint.netloc != origin.netloc:
            raise A2AError("a2a.agent_endpoint_origin_mismatch")
        skills = card.get("skills", [])
        if not isinstance(skills, list) or len(skills) > 200:
            raise A2AError("a2a.invalid_skills")
        self.agent_card = card
        return card

    def send_message(self, message: dict[str, Any], *, message_id: str) -> dict[str, Any]:
        if self.agent_card is None:
            self.discover()
        if not isinstance(message_id, str) or not message_id or len(message_id) > 128:
            raise A2AError("a2a.invalid_message_id")
        if not isinstance(message, dict):
            raise A2AError("a2a.invalid_message")
        # A2A JSON-RPC message/send envelope; the caller supplies authenticated identity.
        return self._request(
            self.agent_card["url"], method="POST",
            payload={"jsonrpc": "2.0", "id": message_id,
                     "method": "message/send", "params": {"message": message}},
        )
