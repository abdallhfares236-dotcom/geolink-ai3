"""A2A client with authenticated task lifecycle, polling and bounded SSE updates.

Authentication is injected by the trusted caller; this module never discovers or
persists credentials and never follows redirects across origins.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable


class A2AError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise A2AError("a2a.redirect_rejected")


class A2AClient:
    TERMINAL_STATES = frozenset({"completed", "failed", "canceled", "rejected"})

    def __init__(self, base_url: str, *, bearer_token: str | None = None,
                 token_provider: Callable[[], str] | None = None,
                 api_key: str | None = None, api_key_header: str | None = None,
                 timeout: float = 10.0, max_response_bytes: int = 1_000_000):
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme != "https" and not (
            parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        ):
            raise A2AError("a2a.insecure_endpoint")
        if not parsed.hostname or parsed.username or parsed.password or parsed.fragment or parsed.query:
            raise A2AError("a2a.invalid_endpoint")
        if bearer_token is not None and token_provider is not None:
            raise A2AError("a2a.choose_one_bearer_source")
        if api_key is not None:
            if not isinstance(api_key, str) or not api_key.strip() or "\r" in api_key or "\n" in api_key:
                raise A2AError("a2a.invalid_api_key")
            if not isinstance(api_key_header, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}", api_key_header):
                raise A2AError("a2a.invalid_api_key_header")
        elif api_key_header is not None:
            raise A2AError("a2a.api_key_header_without_key")
        self.api_key = api_key.strip() if api_key else None
        self.api_key_header = api_key_header
        self.base_url = base_url.rstrip("/")
        self.bearer_token = self._validate_token(bearer_token) if bearer_token is not None else None
        if token_provider is not None and not callable(token_provider):
            raise A2AError("a2a.invalid_token_provider")
        self.token_provider = token_provider
        self.timeout = max(0.2, min(float(timeout), 30.0))
        self.max_response_bytes = max(1024, min(int(max_response_bytes), 4_000_000))
        self._opener = urllib.request.build_opener(_NoRedirect())
        self.agent_card: dict[str, Any] | None = None
        self.endpoint_url: str | None = None
        self.protocol_version = "0.2"
        self.security_requirements: list[dict[str, Any]] = []

    @staticmethod
    def _validate_token(token: Any) -> str:
        if not isinstance(token, str) or not token.strip() or "\r" in token or "\n" in token:
            raise A2AError("a2a.invalid_bearer_token")
        return token.strip()

    def _request(self, url: str, *, method: str = "GET",
                 payload: dict[str, Any] | None = None,
                 idempotency_key: str | None = None) -> dict[str, Any]:
        target = urllib.parse.urlsplit(url)
        origin = urllib.parse.urlsplit(self.base_url)
        if target.scheme != origin.scheme or target.netloc != origin.netloc or target.username or target.password or target.fragment:
            raise A2AError("a2a.request_origin_mismatch")
        headers = {"Accept": "application/json"}
        token = self.token_provider() if self.token_provider else self.bearer_token
        if token is not None:
            headers["Authorization"] = "Bearer " + self._validate_token(token)
        if self.api_key is not None and self.api_key_header is not None:
            headers[self.api_key_header] = self.api_key
        if idempotency_key is not None:
            if not isinstance(idempotency_key, str) or not idempotency_key or len(idempotency_key) > 128:
                raise A2AError("a2a.invalid_idempotency_key")
            headers["Idempotency-Key"] = idempotency_key
        data = None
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
        except urllib.error.HTTPError as exc:
            raise A2AError(f"a2a.http_{exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError):
            raise A2AError("a2a.transport_failed") from None
        if not isinstance(result, dict) or "error" in result:
            raise A2AError("a2a.invalid_response")
        if result.get("jsonrpc") == "2.0" and "result" not in result:
            raise A2AError("a2a.missing_result")
        return result

    def discover(self) -> dict[str, Any]:
        card = self._request(self.base_url + "/.well-known/agent-card.json")
        if not isinstance(card.get("name"), str):
            raise A2AError("a2a.invalid_agent_card")
        interfaces = card.get("supportedInterfaces")
        if isinstance(interfaces, list) and interfaces:
            selected = next((item for item in interfaces
                             if isinstance(item, dict)
                             and str(item.get("protocolBinding", "")).lower() in {"jsonrpc", "json-rpc"}), None)
            if selected is None or not isinstance(selected.get("url"), str):
                raise A2AError("a2a.no_supported_jsonrpc_interface")
            endpoint_url = selected["url"]
            version = selected.get("protocolVersion", "1.0")
            if not isinstance(version, str):
                raise A2AError("a2a.invalid_protocol_version")
            self.protocol_version = version
        else:
            endpoint_url = card.get("url")
            if not isinstance(endpoint_url, str):
                raise A2AError("a2a.invalid_agent_card")
            self.protocol_version = "0.2"
        endpoint = urllib.parse.urlsplit(endpoint_url)
        origin = urllib.parse.urlsplit(self.base_url)
        if (endpoint.scheme != origin.scheme or endpoint.netloc != origin.netloc
                or endpoint.username or endpoint.password or endpoint.fragment):
            raise A2AError("a2a.agent_endpoint_origin_mismatch")
        skills = card.get("skills", [])
        if not isinstance(skills, list) or len(skills) > 200:
            raise A2AError("a2a.invalid_skills")
        security = card.get("security", [])
        schemes = card.get("securitySchemes", {})
        if not isinstance(security, list) or not isinstance(schemes, dict):
            raise A2AError("a2a.invalid_security_declaration")
        for requirement in security:
            if not isinstance(requirement, dict) or any(name not in schemes for name in requirement):
                raise A2AError("a2a.invalid_security_requirement")
            for name in requirement:
                scheme = schemes[name]
                if not isinstance(scheme, dict):
                    raise A2AError("a2a.unsupported_auth_scheme")
                api_scheme = scheme.get("apiKeySecurityScheme")
                if api_scheme is not None:
                    if not isinstance(api_scheme, dict) or api_scheme.get("in") != "header" or not isinstance(api_scheme.get("name"), str):
                        raise A2AError("a2a.unsupported_api_key_scheme")
                    if self.api_key_header != api_scheme["name"]:
                        raise A2AError("a2a.api_key_header_mismatch")
                elif not any(
                    kind in scheme for kind in ("httpAuthSecurityScheme", "oauth2SecurityScheme",
                                                "openIdConnectSecurityScheme")
                ):
                    raise A2AError("a2a.unsupported_auth_scheme")
                http_auth = scheme.get("httpAuthSecurityScheme")
                if isinstance(http_auth, dict) and str(http_auth.get("scheme", "")).lower() != "bearer":
                    raise A2AError("a2a.unsupported_http_auth_scheme")
        self.security_requirements = security
        self.endpoint_url = endpoint_url
        self.agent_card = card
        return card

    def _endpoint(self) -> str:
        if self.agent_card is None:
            self.discover()
        if self.security_requirements:
            schemes = self.agent_card.get("securitySchemes", {})
            satisfied = False
            for requirement in self.security_requirements:
                requirement_satisfied = True
                for name in requirement:
                    scheme = schemes.get(name)
                    if not isinstance(scheme, dict):
                        raise A2AError("a2a.invalid_security_requirement")
                    if "apiKeySecurityScheme" in scheme:
                        requirement_satisfied = requirement_satisfied and (
                            self.api_key is not None and self.api_key_header == scheme["apiKeySecurityScheme"].get("name")
                        )
                    else:
                        requirement_satisfied = requirement_satisfied and (
                            self.bearer_token is not None or self.token_provider is not None
                        )
                satisfied = satisfied or requirement_satisfied
            if not satisfied:
                raise A2AError("a2a.auth_required")
        return self.endpoint_url or self.agent_card["url"]

    def _method(self, legacy: str, current: str) -> str:
        return current if self.protocol_version.split(".", 1)[0] == "1" else legacy

    def send_message(self, message: dict[str, Any], *, message_id: str) -> dict[str, Any]:
        if not isinstance(message_id, str) or not message_id or len(message_id) > 128:
            raise A2AError("a2a.invalid_message_id")
        if not isinstance(message, dict):
            raise A2AError("a2a.invalid_message")
        message_payload = dict(message)
        message_payload.setdefault("messageId", message_id)
        if message_payload.get("role") not in {"user", "agent"} or not isinstance(message_payload.get("parts"), list):
            raise A2AError("a2a.invalid_message_shape")
        return self._request(
            self._endpoint(), method="POST",
            payload={"jsonrpc": "2.0", "id": message_id,
                     "method": self._method("message/send", "SendMessage"), "params": {"message": message_payload}},
            idempotency_key=message_id,
        )

    @staticmethod
    def _task_id(task_id: str) -> str:
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 200:
            raise A2AError("a2a.invalid_task_id")
        return task_id.strip()

    def get_task(self, task_id: str, *, history_length: int = 20) -> dict[str, Any]:
        task_id = self._task_id(task_id)
        if isinstance(history_length, bool) or not isinstance(history_length, int) or not 0 <= history_length <= 100:
            raise A2AError("a2a.invalid_history_length")
        return self._request(self._endpoint(), method="POST", payload={
            "jsonrpc": "2.0", "id": "get-" + task_id[:100], "method": self._method("tasks/get", "GetTask"),
            "params": {"id": task_id, "historyLength": history_length},
        })

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        task_id = self._task_id(task_id)
        return self._request(self._endpoint(), method="POST", payload={
            "jsonrpc": "2.0", "id": "cancel-" + task_id[:90], "method": self._method("tasks/cancel", "CancelTask"),
            "params": {"id": task_id},
        }, idempotency_key="cancel:" + hashlib.sha256(task_id.encode()).hexdigest())


    def subscribe_task(self, task_id: str, *, on_update: Callable[[dict[str, Any]], None] | None = None,
                       timeout_seconds: float = 60.0, max_events: int = 100) -> dict[str, Any]:
        """Consume A2A 1.0 SubscribeToTask server-sent events with strict bounds."""
        task_id = self._task_id(task_id)
        if self.protocol_version.split(".", 1)[0] != "1":
            raise A2AError("a2a.streaming_requires_v1")
        if on_update is not None and not callable(on_update):
            raise A2AError("a2a.invalid_update_callback")
        if isinstance(timeout_seconds, bool) or not 0.1 <= float(timeout_seconds) <= 300:
            raise A2AError("a2a.invalid_poll_timeout")
        if isinstance(max_events, bool) or not isinstance(max_events, int) or not 1 <= max_events <= 200:
            raise A2AError("a2a.invalid_event_limit")
        endpoint = self._endpoint()
        target = urllib.parse.urlsplit(endpoint)
        origin = urllib.parse.urlsplit(self.base_url)
        if target.scheme != origin.scheme or target.netloc != origin.netloc:
            raise A2AError("a2a.request_origin_mismatch")
        headers = {"Accept": "text/event-stream", "Content-Type": "application/json"}
        token = self.token_provider() if self.token_provider else self.bearer_token
        if token is not None:
            headers["Authorization"] = "Bearer " + self._validate_token(token)
        if self.api_key is not None and self.api_key_header is not None:
            headers[self.api_key_header] = self.api_key
        payload = {"jsonrpc": "2.0", "id": "subscribe-" + task_id[:90],
                   "method": "SubscribeToTask", "params": {"id": task_id}}
        request = urllib.request.Request(
            endpoint, data=json.dumps(payload).encode("utf-8"),
            headers=headers, method="POST",
        )
        updates: list[dict[str, Any]] = []
        total_bytes = 0
        data_lines: list[bytes] = []
        deadline = time.monotonic() + float(timeout_seconds)
        last: dict[str, Any] | None = None
        try:
            with self._opener.open(request, timeout=min(self.timeout, float(timeout_seconds))) as response:
                content_type = response.headers.get("Content-Type", "")
                if "text/event-stream" not in content_type.lower():
                    raise A2AError("a2a.invalid_event_stream_content_type")
                while len(updates) < max_events and time.monotonic() < deadline:
                    line = response.readline()
                    if not line:
                        break
                    total_bytes += len(line)
                    if total_bytes > self.max_response_bytes:
                        raise A2AError("a2a.response_too_large")
                    if line in (b"\n", b"\r\n"):
                        if not data_lines:
                            continue
                        raw = b"\n".join(data_lines).decode("utf-8")
                        data_lines.clear()
                        if raw.strip() == "[DONE]":
                            break
                        try:
                            event = json.loads(raw)
                        except (UnicodeError, ValueError):
                            raise A2AError("a2a.invalid_sse_event") from None
                        if not isinstance(event, dict) or "error" in event:
                            raise A2AError("a2a.remote_task_stream_error")
                        result = event.get("result", event)
                        if not isinstance(result, dict):
                            raise A2AError("a2a.invalid_stream_response")
                        # A2A 1.0 StreamResponse is a one-of Task, statusUpdate,
                        # or artifactUpdate. Retain compatibility with early
                        # implementations that emitted the Task directly.
                        variants = [key for key in ("task", "statusUpdate", "artifactUpdate")
                                    if key in result]
                        if variants:
                            if len(variants) != 1:
                                raise A2AError("a2a.invalid_stream_response")
                            kind = variants[0]
                            item = result[kind]
                            if not isinstance(item, dict):
                                raise A2AError("a2a.invalid_stream_response")
                            update = {kind: item}
                            if kind == "task":
                                last = item
                            elif kind == "statusUpdate":
                                status = item.get("status")
                                if not isinstance(status, dict):
                                    raise A2AError("a2a.invalid_stream_response")
                                state = status.get("state")
                            else:
                                state = None
                        elif isinstance(result.get("id"), str) and isinstance(result.get("status"), dict):
                            # Compatibility form: bare Task object.
                            last = result
                            update = result
                            state = result["status"].get("state")
                        else:
                            raise A2AError("a2a.invalid_stream_response")
                        updates.append(update)
                        if on_update:
                            on_update(update)
                        if variants and kind == "task":
                            status = item.get("status")
                            state = status.get("state") if isinstance(status, dict) else None
                        if isinstance(state, str) and state.startswith("TASK_STATE_"):
                            state = state[len("TASK_STATE_"):].lower()
                        if state in self.TERMINAL_STATES:
                            return {"status": state, "task": last, "updates": updates}
                    elif line.startswith(b"data:"):
                        data_lines.append(line[5:].strip())
        except A2AError:
            raise
        except urllib.error.HTTPError as exc:
            raise A2AError(f"a2a.http_{exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError, UnicodeError):
            raise A2AError("a2a.stream_transport_failed") from None
        last = updates[-1] if updates else None
        return {"status": "stream_ended", "task": last, "updates": updates}

    def poll_task(self, task_id: str, *, interval_seconds: float = 2.0,
                  timeout_seconds: float = 60.0, on_update: Callable[[dict[str, Any]], None] | None = None
                  ) -> dict[str, Any]:
        """Poll task state and emit each distinct snapshot until terminal or deadline."""
        self._task_id(task_id)
        if isinstance(interval_seconds, bool) or not 0.1 <= float(interval_seconds) <= 15:
            raise A2AError("a2a.invalid_poll_interval")
        if isinstance(timeout_seconds, bool) or not 0.1 <= float(timeout_seconds) <= 300:
            raise A2AError("a2a.invalid_poll_timeout")
        if on_update is not None and not callable(on_update):
            raise A2AError("a2a.invalid_update_callback")
        deadline = time.monotonic() + float(timeout_seconds)
        updates: list[dict[str, Any]] = []
        previous = None
        while True:
            snapshot = self.get_task(task_id)
            result = snapshot.get("result", snapshot)
            task = result.get("task", result) if isinstance(result, dict) else {}
            if not isinstance(task, dict):
                raise A2AError("a2a.invalid_task_snapshot")
            state = ((task.get("status") or {}).get("state")
                     if isinstance(task.get("status"), dict) else task.get("state"))
            if isinstance(state, str) and state.startswith("TASK_STATE_"):
                state = state[len("TASK_STATE_"):].lower()
            fingerprint = json.dumps(task, sort_keys=True, ensure_ascii=False, default=str)
            if fingerprint != previous:
                updates.append(task)
                previous = fingerprint
                if on_update:
                    on_update(task)
            if state in self.TERMINAL_STATES:
                return {"status": state, "task": task, "updates": updates}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {"status": "deadline_exceeded", "task": task, "updates": updates}
            time.sleep(min(float(interval_seconds), remaining))
