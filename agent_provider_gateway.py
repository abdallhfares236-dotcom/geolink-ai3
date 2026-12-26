"""Fail-closed OpenRouter free-tier adapter for the provider-neutral chat agent."""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Mapping, Sequence

from agent_protocol import AgentMessage, AgentModelTurn, AgentToolCall, AgentToolSpec
from provider_registry import ProviderPolicyError, ProviderRegistry


class AgentProviderError(RuntimeError):
    """A provider request was rejected or could not be safely normalized."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OpenRouterFreeAgentGateway:
    """One-shot-at-a-time OpenRouter adapter restricted to explicitly approved :free models."""

    ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
    MAX_RESPONSE_BYTES = 1_000_000
    MAX_OUTPUT_TOKENS = 2048
    MODE_PROFILES = {
        "متكيف": {"instruction": "You are GeoLink AI. Be accurate, concise, and practical."},
        "تحليل أعمق": {"instruction": "Analyze carefully, verify assumptions, and report evidence."},
        "برمجة ومهام معقدة": {"instruction": "Solve engineering tasks carefully and validate edge cases."},
        "تخطيط ومهام طويلة": {"instruction": "Break long tasks into verifiable steps and track dependencies."},
    }

    def __init__(
        self,
        model_name: str,
        *,
        environ: Mapping[str, str] | None = None,
        timeout: float = 25.0,
        transport: Any = None,
    ) -> None:
        if not isinstance(model_name, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}:free", model_name
        ) or model_name == "explicit-model:free":
            raise AgentProviderError("OpenRouter requires an explicit :free model identifier")
        env = os.environ if environ is None else dict(environ)
        self.registry = ProviderRegistry(environ=env)
        allowed = {
            item.strip().lower()
            for item in str(env.get("GEOLINK_ALLOWED_PROVIDERS", "")).split(",")
            if item.strip()
        }
        allow_free = str(env.get("GEOLINK_ALLOW_FREE_CALLS", "")).strip().lower() == "true"
        try:
            self.registry.select(
                "openrouter",
                allowed_providers=allowed,
                allow_free_calls=allow_free,
                model_name=model_name,
            )
        except ProviderPolicyError as exc:
            raise AgentProviderError(str(exc)) from None
        self.api_key = str(env.get("OPENROUTER_API_KEY", "")).strip()
        if not self.api_key:
            raise AgentProviderError("OpenRouter credential is not configured")
        self.model_name = model_name
        self.timeout = max(3.0, min(float(timeout), 60.0))
        self.transport = transport or self._send_json

    @staticmethod
    def _json_object(value: Any) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            raise AgentProviderError("tool arguments must be a JSON object")
        try:
            encoded = json.dumps(dict(value), ensure_ascii=False, allow_nan=False)
            if len(encoded.encode("utf-8")) > 128 * 1024:
                raise AgentProviderError("tool arguments exceed size limit")
            return json.loads(encoded)
        except (TypeError, ValueError):
            raise AgentProviderError("tool arguments are not valid JSON") from None

    @classmethod
    def _tool_specs(cls, tools: Sequence[AgentToolSpec] | None) -> list[AgentToolSpec]:
        specs = list(tools or ())
        if len(specs) > 64:
            raise AgentProviderError("too many tool declarations")
        names: set[str] = set()
        for spec in specs:
            if not isinstance(spec, AgentToolSpec) or not re.fullmatch(
                r"[a-z][a-z0-9_.-]{1,63}", spec.name
            ):
                raise AgentProviderError("invalid tool declaration")
            if spec.name in names:
                raise AgentProviderError("duplicate tool declaration")
            names.add(spec.name)
            cls._json_object(spec.input_schema)
        return specs

    @classmethod
    def _messages(
        cls, messages: Sequence[AgentMessage], system_prompt: str
    ) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for message in messages:
            if not isinstance(message, AgentMessage) or message.role not in {
                "user", "assistant", "tool"
            }:
                raise AgentProviderError("invalid agent message")
            if message.role == "user":
                result.append({"role": "user", "content": message.content})
            elif message.role == "assistant":
                item: dict[str, Any] = {
                    "role": "assistant", "content": message.content or None
                }
                if message.tool_calls:
                    item["tool_calls"] = [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": json.dumps(
                                    dict(call.arguments), ensure_ascii=False, allow_nan=False
                                ),
                            },
                        }
                        for call in message.tool_calls
                    ]
                result.append(item)
            else:
                if not message.tool_call_id:
                    raise AgentProviderError("tool result is missing its call id")
                result.append({
                    "role": "tool",
                    "tool_call_id": message.tool_call_id,
                    "content": message.content,
                })
        return result

    @classmethod
    def _send_json(
        cls, *, url: str, headers: Mapping[str, str],
        body: Mapping[str, Any], timeout: float
    ) -> Mapping[str, Any]:
        request = urllib.request.Request(
            url=url,
            data=json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8"),
            headers=dict(headers),
            method="POST",
        )
        try:
            with urllib.request.build_opener(_NoRedirectHandler()).open(
                request, timeout=timeout
            ) as response:
                raw = response.read(cls.MAX_RESPONSE_BYTES + 1)
            if len(raw) > cls.MAX_RESPONSE_BYTES:
                raise AgentProviderError("provider response exceeded size limit")
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            raise AgentProviderError(f"OpenRouter returned HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise AgentProviderError("OpenRouter connection failed") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise AgentProviderError("OpenRouter returned invalid JSON") from None
        if not isinstance(payload, Mapping):
            raise AgentProviderError("OpenRouter response must be an object")
        return payload

    def generate_agent_step(
        self,
        messages: Sequence[AgentMessage],
        tools: Sequence[AgentToolSpec] | None = None,
        mode: str = "متكيف",
    ) -> AgentModelTurn:
        if not messages:
            raise AgentProviderError("messages must not be empty")
        specs = self._tool_specs(tools)
        profile = self.MODE_PROFILES.get(mode, self.MODE_PROFILES["متكيف"])
        system_prompt = str(profile.get("instruction", ""))
        body: dict[str, Any] = {
            "model": self.model_name,
            "messages": self._messages(messages, system_prompt),
            "max_tokens": self.MAX_OUTPUT_TOKENS,
        }
        if specs:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": dict(spec.input_schema),
                    },
                }
                for spec in specs
            ]
        payload = self.transport(
            url=self.ENDPOINT,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            body=body,
            timeout=self.timeout,
        )
        if not isinstance(payload, Mapping):
            raise AgentProviderError("OpenRouter response must be an object")
        choices = payload.get("choices") or []
        if not choices or not isinstance(choices[0], Mapping):
            raise AgentProviderError("OpenRouter returned no assistant choice")
        message = choices[0].get("message") or {}
        if not isinstance(message, Mapping):
            raise AgentProviderError("OpenRouter returned an invalid assistant message")
        content = message.get("content")
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            text = "".join(
                str(part.get("text") or "")
                for part in content if isinstance(part, Mapping)
            ).strip()
        else:
            text = ""
        declared = {spec.name for spec in specs}
        calls: list[AgentToolCall] = []
        for item in message.get("tool_calls") or []:
            if not isinstance(item, Mapping):
                raise AgentProviderError("invalid tool call")
            function = item.get("function") or {}
            if not isinstance(function, Mapping):
                raise AgentProviderError("invalid function call")
            name = str(function.get("name") or "")
            call_id = str(item.get("id") or "")
            try:
                arguments = json.loads(function.get("arguments") or "{}")
            except (TypeError, ValueError):
                raise AgentProviderError("malformed tool arguments") from None
            if not call_id or not name:
                raise AgentProviderError("tool call is missing its id or name")
            if name not in declared:
                raise AgentProviderError("provider proposed an undeclared tool")
            calls.append(AgentToolCall(call_id, name, self._json_object(arguments)))
        usage_raw = payload.get("usage") or {}
        usage: dict[str, int] = {}
        if isinstance(usage_raw, Mapping):
            for target, source in (
                ("input_tokens", "prompt_tokens"),
                ("output_tokens", "completion_tokens"),
                ("total_tokens", "total_tokens"),
            ):
                value = usage_raw.get(source)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    usage[target] = value
            if "total_tokens" not in usage and {
                "input_tokens", "output_tokens"
            }.issubset(usage):
                usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]
        return AgentModelTurn(
            content=text,
            tool_calls=tuple(calls),
            finish_reason=str(choices[0].get("finish_reason") or "") or None,
            usage=usage,
        )
