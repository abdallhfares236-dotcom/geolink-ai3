"""In-memory OAuth 2.0 client-credentials token provider for trusted service agents.

Credentials are injected by the host application and are never persisted or logged.
Only HTTPS token endpoints are accepted (HTTP loopback is allowed for local tests).
"""
from __future__ import annotations

import base64
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class OAuthTokenError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise OAuthTokenError("oauth.redirect_rejected")


class OAuth2ClientCredentials:
    def __init__(self, token_url: str, client_id: str, client_secret: str, *,
                 scopes: tuple[str, ...] = (), audience: str | None = None,
                 timeout_seconds: float = 10.0):
        parsed = urllib.parse.urlsplit(token_url)
        if parsed.scheme != "https" and not (
            parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        ):
            raise ValueError("OAuth token endpoint must use HTTPS or loopback HTTP")
        if not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            raise ValueError("invalid OAuth token endpoint")
        if not isinstance(client_id, str) or not client_id or not isinstance(client_secret, str) or not client_secret:
            raise ValueError("OAuth client credentials are required")
        if not isinstance(scopes, tuple) or any(not isinstance(x, str) or not x.strip() for x in scopes):
            raise ValueError("scopes must be a tuple of non-empty strings")
        if isinstance(timeout_seconds, bool) or not 1 <= float(timeout_seconds) <= 30:
            raise ValueError("timeout_seconds must be between 1 and 30")
        self.token_url = token_url
        self._client_id = client_id
        self._client_secret = client_secret
        self.scopes = scopes
        self.audience = audience
        self.timeout_seconds = float(timeout_seconds)
        self._access_token: str | None = None
        self._expires_at = 0.0
        self._lock = threading.Lock()
        self._opener = urllib.request.build_opener(_NoRedirect())

    def __call__(self) -> str:
        with self._lock:
            if self._access_token and time.monotonic() < self._expires_at - 30:
                return self._access_token
            return self._fetch_token()

    def _fetch_token(self) -> str:
        fields = {"grant_type": "client_credentials"}
        if self.scopes:
            fields["scope"] = " ".join(self.scopes)
        if self.audience:
            fields["audience"] = self.audience
        body = urllib.parse.urlencode(fields).encode("ascii")
        credentials = base64.b64encode(
            (self._client_id + ":" + self._client_secret).encode("utf-8")
        ).decode("ascii")
        request = urllib.request.Request(
            self.token_url, data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Authorization": "Basic " + credentials, "Accept": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=self.timeout_seconds) as response:
                raw = response.read(64 * 1024 + 1)
        except urllib.error.HTTPError as exc:
            raise OAuthTokenError(f"oauth.http_{exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise OAuthTokenError("oauth.transport_failed") from None
        if len(raw) > 64 * 1024:
            raise OAuthTokenError("oauth.response_too_large")
        try:
            payload: Any = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise OAuthTokenError("oauth.invalid_json") from None
        token = payload.get("access_token") if isinstance(payload, dict) else None
        token_type = payload.get("token_type", "Bearer") if isinstance(payload, dict) else None
        expires = payload.get("expires_in", 300) if isinstance(payload, dict) else None
        if (not isinstance(token, str) or not token or "\r" in token or "\n" in token
                or not isinstance(token_type, str) or token_type.lower() != "bearer"
                or isinstance(expires, bool) or not isinstance(expires, (int, float)) or expires <= 0):
            raise OAuthTokenError("oauth.invalid_token_response")
        self._access_token = token
        self._expires_at = time.monotonic() + max(30.0, min(float(expires), 86400.0))
        return token
