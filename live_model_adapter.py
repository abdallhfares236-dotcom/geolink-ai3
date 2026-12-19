"""Explicitly authorized live model tool-calling adapters for registered providers.

Supports Gemini native function calling and OpenAI-compatible Chat Completions
(OpenAI, Groq, DeepSeek). No fallback, automatic provider switching or hidden
credential discovery beyond the documented environment variables.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping

from model_gateway import ModelGateway


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse provider redirects so credentials never follow a changed endpoint."""

    def redirect_request(self, request, fp, code, msg, headers, new_url):
        return None


def _provider_urlopen(request: urllib.request.Request, *, timeout: float):
    """Open one provider request without following HTTP redirects."""
    opener = urllib.request.build_opener(_NoRedirect())
    return opener.open(request, timeout=timeout)


class LiveProviderError(RuntimeError):
    pass


class LiveModelToolAdapter:
    """Callable adapter accepted by ModelToolLoop; one network attempt per round."""

    ENV_KEYS = {
        "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        "openai": ("OPENAI_API_KEY",),
        "groq": ("GROQ_API_KEY",),
        "deepseek": ("DEEPSEEK_API_KEY",),
        "ollama": (),
        "anthropic": ("ANTHROPIC_API_KEY",),
        "huggingface": ("HF_TOKEN",),
    }

    def __init__(
        self, provider: str, interop: Any, *, model: str | None = None,
        api_key: str | None = None, environ: Mapping[str, str] | None = None,
        allow_live: bool = False, allowed_providers: set[str] | None = None,
        timeout_seconds: float = 30.0, max_response_bytes: int = 1_000_000,
        temperature: float = 0.2,
    ) -> None:
        provider = provider.strip().lower() if isinstance(provider, str) else ""
        provider_defaults = {**ModelGateway.PROVIDER_DEFAULTS, "ollama": ("llama3.2", "http://127.0.0.1:11434")}
        if provider not in provider_defaults:
            raise LiveProviderError("provider.not_supported")
        if allow_live is not True or allowed_providers is None or provider not in allowed_providers:
            raise LiveProviderError("provider.live_call_not_authorized")
        if not callable(getattr(interop, "openai_chat_completions_tools", None)) or not callable(
            getattr(interop, "gemini_function_declarations", None)
        ):
            raise TypeError("interop must expose provider tool schemas")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 1 <= timeout_seconds <= 60:
            raise ValueError("timeout_seconds must be between 1 and 60")
        if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0 <= temperature <= 2:
            raise ValueError("temperature must be between 0 and 2")
        self.provider = provider
        self.model = model or provider_defaults[provider][0]
        if provider == "huggingface" and (model is None or ":" not in model.rsplit("/", 1)[-1]):
            raise LiveProviderError("provider.huggingface_requires_pinned_inference_provider")
        self.interop = interop
        self.timeout_seconds = float(timeout_seconds)
        self.max_response_bytes = max(1024, min(int(max_response_bytes), 4_000_000))
        self.temperature = float(temperature)
        source = os.environ if environ is None else environ
        self.api_key = (api_key or next((source.get(k, "").strip() for k in self.ENV_KEYS[provider] if source.get(k, "").strip()), "")).strip()
        if provider != "ollama" and not self.api_key:
            raise LiveProviderError("provider.credentials_not_configured")
        self.base_url = provider_defaults[provider][1]
        if provider == "ollama":
            supplied = str(source.get("OLLAMA_BASE_URL", self.base_url)).rstrip("/")
            parsed = urllib.parse.urlsplit(supplied)
            if parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"} or parsed.username or parsed.password:
                raise LiveProviderError("provider.ollama_must_be_loopback")
            self.base_url = supplied

    @staticmethod
    def _json(raw: bytes) -> dict[str, Any]:
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise LiveProviderError("provider.invalid_json_response") from None
        if not isinstance(value, dict):
            raise LiveProviderError("provider.invalid_response_shape")
        return value

    def _post(self, url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        encoded = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(encoded) > 512_000:
            raise LiveProviderError("provider.request_too_large")
        parsed = urllib.parse.urlsplit(url)
        is_loopback_http = parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if parsed.scheme != "https" and not is_loopback_http:
            raise LiveProviderError("provider.insecure_endpoint")
        request = urllib.request.Request(url, data=encoded, headers=headers, method="POST")
        try:
            with _provider_urlopen(request, timeout=self.timeout_seconds) as response:
                raw = response.read(self.max_response_bytes + 1)
        except urllib.error.HTTPError as exc:
            # Never include response bodies, headers or credentials in error strings.
            raise LiveProviderError(f"provider.http_{exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise LiveProviderError("provider.transport_failed") from None
        if len(raw) > self.max_response_bytes:
            raise LiveProviderError("provider.response_too_large")
        result = self._json(raw)
        if "error" in result:
            raise LiveProviderError("provider.remote_error")
        return result

    @staticmethod
    def _parse_tool_arguments(value: Any) -> dict[str, Any]:
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                raise LiveProviderError("provider.invalid_tool_arguments") from None
        if not isinstance(value, dict):
            raise LiveProviderError("provider.invalid_tool_arguments")
        json.dumps(value, allow_nan=False)
        return value

    def _openai_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        for item in messages:
            role = item.get("role")
            if role == "tool":
                content = item.get("content")
                if isinstance(content, dict) and content.get("type") == "function_call_output":
                    output.append({"role": "tool", "tool_call_id": content["call_id"],
                                   "content": str(content.get("output", ""))})
                else:
                    output.append({"role": "tool", "content": json.dumps(content, ensure_ascii=False)})
            elif role == "assistant" and isinstance(item.get("tool_calls"), list):
                calls = []
                for raw in item["tool_calls"]:
                    calls.append({
                        "id": raw.get("call_id") or raw.get("id"),
                        "type": "function",
                        "function": {"name": raw.get("name"),
                                     "arguments": json.dumps(self._parse_tool_arguments(raw.get("arguments", {})),
                                                             ensure_ascii=False)},
                    })
                output.append({"role": "assistant", "tool_calls": calls})
            else:
                output.append({"role": role if role in {"system", "user", "assistant"} else "user",
                               "content": str(item.get("content", ""))})
        return output

    def _anthropic_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        output = []
        for item in messages:
            role = item.get("role")
            if role == "system":
                continue
            if role == "assistant" and isinstance(item.get("tool_calls"), list):
                blocks = []
                for raw in item["tool_calls"]:
                    blocks.append({"type": "tool_use", "id": raw.get("id") or raw.get("call_id"),
                                   "name": raw.get("name"),
                                   "input": self._parse_tool_arguments(raw.get("input", raw.get("arguments", {})))})
                output.append({"role": "assistant", "content": blocks})
            elif role == "tool":
                content = item.get("content")
                if isinstance(content, dict) and content.get("type") == "tool_result":
                    output.append({"role": "user", "content": [content]})
                else:
                    output.append({"role": "user", "content": str(content)})
            else:
                output.append({"role": "user" if role == "user" else "assistant",
                               "content": str(item.get("content", ""))})
        return output

    def _gemini_contents(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        contents = []
        for item in messages:
            role = item.get("role")
            if role == "tool":
                content = item.get("content")
                if isinstance(content, dict) and isinstance(content.get("function_response"), dict):
                    response = content["function_response"]
                    contents.append({"role": "user", "parts": [{"functionResponse": {
                        "name": response.get("name"), "response": response.get("response", {})
                    }}]})
                else:
                    contents.append({"role": "user", "parts": [{"text": str(content)}]})
            elif role == "assistant" and isinstance(item.get("tool_calls"), list):
                parts = []
                for raw in item["tool_calls"]:
                    parts.append({"functionCall": {"name": raw.get("name"),
                                  "args": self._parse_tool_arguments(raw.get("arguments", {}))}})
                contents.append({"role": "model", "parts": parts})
            else:
                contents.append({"role": "user" if role == "user" else "model",
                                 "parts": [{"text": str(item.get("content", ""))}]})
        return contents

    def __call__(self, messages: list[dict[str, Any]], round_index: int) -> dict[str, Any]:
        if not isinstance(messages, list) or not messages or not isinstance(round_index, int) or round_index < 0:
            raise LiveProviderError("provider.invalid_conversation")
        started = time.perf_counter()
        if self.provider == "anthropic":
            tools = [{"name": item["name"], "description": item["description"],
                      "input_schema": item["parameters"]}
                     for item in self.interop._definitions()]
            body = {"model": self.model, "max_tokens": 2048,
                    "messages": self._anthropic_messages(messages), "tools": tools}
            system = next((str(item.get("content", "")) for item in messages
                           if item.get("role") == "system"), "")
            if system:
                body["system"] = system
            response = self._post(self.base_url + "/v1/messages", body, {
                "Content-Type": "application/json", "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            })
            calls, texts = [], []
            for block in response.get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    calls.append({"type": "tool_use", "id": block.get("id"),
                                  "name": block.get("name"), "input": block.get("input", {})})
                elif block.get("type") == "text":
                    texts.append(str(block.get("text", "")))
            return {"tool_calls": calls, "text": "".join(texts), "provider": self.provider,
                    "model": self.model, "latency_ms": round((time.perf_counter()-started)*1000, 2),
                    "usage": response.get("usage", {})}
        if self.provider == "gemini":
            declarations = self.interop.gemini_function_declarations()
            url = (f"{self.base_url}/v1beta/models/{urllib.parse.quote(self.model, safe='')}:generateContent")
            body = {"contents": self._gemini_contents(messages), "tools": [{"functionDeclarations": declarations}],
                    "generationConfig": {"temperature": self.temperature}}
            headers = {"Content-Type": "application/json", "x-goog-api-key": self.api_key}
            response = self._post(url, body, headers)
            candidates = response.get("candidates") or []
            if not candidates:
                raise LiveProviderError("provider.empty_candidates")
            parts = ((candidates[0].get("content") or {}).get("parts") or [])
            calls = []
            texts = []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                if isinstance(part.get("functionCall"), dict):
                    fc = part["functionCall"]
                    calls.append({"name": fc.get("name"), "args": fc.get("args", {}), "id": fc.get("id")})
                if isinstance(part.get("text"), str):
                    texts.append(part["text"])
            return {"tool_calls": calls, "text": "".join(texts), "provider": self.provider,
                    "model": self.model, "latency_ms": round((time.perf_counter()-started)*1000, 2),
                    "usage": response.get("usageMetadata", {})}
        tools = self.interop.openai_chat_completions_tools()
        url = self.base_url + "/v1/chat/completions"
        body = {"model": self.model, "messages": self._openai_messages(messages),
                "tools": tools, "tool_choice": "auto", "temperature": self.temperature}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        response = self._post(url, body, headers)
        choices = response.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise LiveProviderError("provider.empty_choices")
        message = choices[0].get("message") or {}
        calls = []
        for item in message.get("tool_calls") or []:
            function = item.get("function") or {}
            calls.append({"type": "function_call", "call_id": item.get("id"),
                          "name": function.get("name"),
                          "arguments": self._parse_tool_arguments(function.get("arguments", "{}"))})
        return {"tool_calls": calls, "text": message.get("content") or "",
                "provider": self.provider, "model": self.model,
                "latency_ms": round((time.perf_counter()-started)*1000, 2),
                "usage": response.get("usage", {})}
