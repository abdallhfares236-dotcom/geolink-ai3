"""Provider-neutral tool interoperability for GeoLink model adapters.

This module translates reviewed registry entries into common provider tool
schemas and normalizes provider tool-call envelopes. It never invokes handlers;
dispatch always returns through ToolExecutionEngine authorization and audit.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import hashlib
from collections.abc import Mapping
from typing import Any

from tool_runtime import ToolRegistry, ToolExecutionEngine


class ToolInteropError(ValueError):
    """Raised when a provider tool-call envelope is malformed or untrusted."""


def _read(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            raise ToolInteropError("tool arguments must be valid JSON") from None
    if not isinstance(value, Mapping):
        raise ToolInteropError("tool arguments must be a JSON object")
    try:
        encoded = json.dumps(_plain(value), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise ToolInteropError("tool arguments must be JSON-compatible") from None
    if len(encoded.encode("utf-8")) > 64 * 1024:
        raise ToolInteropError("tool arguments exceed the maximum size")
    return json.loads(encoded)


@dataclass(frozen=True)
class NormalizedToolCall:
    call_id: str | None
    name: str
    arguments: dict[str, Any]
    protocol: str


class ToolInteropAdapter:
    """Expose one reviewed ToolRegistry to OpenAI, Gemini and local adapters."""

    def __init__(self, registry: ToolRegistry) -> None:
        if not isinstance(registry, ToolRegistry):
            raise TypeError("registry must be a ToolRegistry")
        self.registry = registry

    def _definitions(self, names: list[str] | None = None) -> list[dict[str, Any]]:
        selected = set(names) if names is not None else None
        definitions = []
        for item in self.registry.list_tools():
            if selected is not None and item["name"] not in selected:
                continue
            definitions.append({
                "name": item["name"],
                "description": item["description"],
                "parameters": item["input_schema"],
            })
        if selected is not None:
            missing = selected - {item["name"] for item in definitions}
            if missing:
                raise ToolInteropError("requested tool is not registered")
        return definitions

    def openai_responses_tools(self, names: list[str] | None = None) -> list[dict[str, Any]]:
        """Return function tools for the OpenAI Responses API."""
        return [
            {"type": "function", **definition, "strict": False}
            for definition in self._definitions(names)
        ]

    def openai_chat_completions_tools(self, names: list[str] | None = None) -> list[dict[str, Any]]:
        """Return function tools for the OpenAI Chat Completions API."""
        return [
            {"type": "function", "function": definition}
            for definition in self._definitions(names)
        ]

    def gemini_function_declarations(self, names: list[str] | None = None) -> list[dict[str, Any]]:
        """Return function_declarations accepted by Gemini tool configuration."""
        return self._definitions(names)

    def normalize_call(self, raw_call: Any) -> NormalizedToolCall:
        """Normalize Gemini, OpenAI Responses, or Chat Completions call objects."""
        call_type = _read(raw_call, "type")
        function = _read(raw_call, "function")
        if call_type == "tool_use":
            protocol = "anthropic"
            name = _read(raw_call, "name")
            arguments = _read(raw_call, "input", {})
            call_id = _read(raw_call, "id")
        elif function is not None and (_read(raw_call, "tool_call_id") or call_type == "function"):
            protocol = "openai_chat_completions"
            name = _read(function, "name")
            arguments = _read(function, "arguments", {})
            call_id = _read(raw_call, "id") or _read(raw_call, "tool_call_id")
        elif call_type == "function_call" or _read(raw_call, "call_id") is not None:
            protocol = "openai_responses"
            name = _read(raw_call, "name")
            arguments = _read(raw_call, "arguments", {})
            call_id = _read(raw_call, "call_id") or _read(raw_call, "id")
        else:
            protocol = "gemini"
            name = _read(raw_call, "name")
            arguments = _read(raw_call, "args", _read(raw_call, "arguments", {}))
            call_id = _read(raw_call, "id")

        if not isinstance(name, str) or not name:
            raise ToolInteropError("tool call is missing a valid name")
        if self.registry.get(name) is None:
            raise ToolInteropError("model requested a tool that is not registered")
        if call_id is not None and (not isinstance(call_id, str) or len(call_id) > 200):
            raise ToolInteropError("tool call id is invalid")
        return NormalizedToolCall(
            call_id=call_id, name=name, arguments=_json_object(arguments), protocol=protocol
        )

    def dispatch(
        self,
        engine: ToolExecutionEngine,
        raw_call: Any,
        *,
        actor_role: str,
        idempotency_key: str | None = None,
        idempotency_namespace: str | None = None,
        approval_request_id: str | None = None,
        actor_id: str | None = None,
    ) -> tuple[NormalizedToolCall, dict[str, Any]]:
        """Route a model request through the governed execution engine."""
        if not isinstance(engine, ToolExecutionEngine):
            raise TypeError("engine must be a ToolExecutionEngine")
        call = self.normalize_call(raw_call)
        registered = engine.router.resolve(call.name)
        if idempotency_key is None and registered.definition.idempotent:
            if idempotency_namespace:
                args_json = json.dumps(call.arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                identity = f"{idempotency_namespace}:{call.name}:{args_json}"
            elif call.call_id:
                identity = f"{call.protocol}:{call.call_id}"
            else:
                identity = ""
            if identity:
                idempotency_key = "toolcall:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
        result = engine.execute(
            call.name,
            arguments=call.arguments,
            actor_role=actor_role,
            idempotency_key=idempotency_key,
            approval_request_id=approval_request_id,
            actor_id=actor_id,
        )
        return call, result

    @staticmethod
    def format_result(call: NormalizedToolCall, result: dict[str, Any]) -> dict[str, Any]:
        """Format a governed execution result for the originating model protocol."""
        payload = json.dumps(result, ensure_ascii=False, allow_nan=False)
        if call.protocol == "anthropic":
            if not call.call_id:
                raise ToolInteropError("Anthropic tool_use id is required for tool output")
            return {"type": "tool_result", "tool_use_id": call.call_id, "content": payload}
        if call.protocol == "openai_responses":
            if not call.call_id:
                raise ToolInteropError("OpenAI Responses call_id is required for tool output")
            return {"type": "function_call_output", "call_id": call.call_id, "output": payload}
        if call.protocol == "openai_chat_completions":
            if not call.call_id:
                raise ToolInteropError("OpenAI Chat Completions tool call id is required")
            return {"role": "tool", "tool_call_id": call.call_id, "content": payload}
        return {"function_response": {"name": call.name, "response": result}}
