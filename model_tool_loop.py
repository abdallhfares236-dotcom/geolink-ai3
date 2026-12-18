"""Bounded model/tool orchestration over injected provider adapters.

Provider adapters return normalized tool-call envelopes; network/API credentials
remain owned by the provider integration. All tool execution remains governed.
"""
from __future__ import annotations

import time
from typing import Any, Callable


class ToolLoopError(RuntimeError):
    pass


class ModelToolLoop:
    def __init__(self, interop: Any, execution_engine: Any, *,
                 max_rounds: int = 5, max_tool_calls: int = 12,
                 deadline_seconds: float = 60.0):
        if not callable(getattr(interop, "normalize_call", None)) or not callable(getattr(interop, "dispatch", None)):
            raise TypeError("interop must expose normalize_call and dispatch")
        if not callable(getattr(execution_engine, "execute", None)):
            raise TypeError("execution_engine must expose execute")
        self.interop = interop
        self.execution_engine = execution_engine
        self.max_rounds = max(1, min(int(max_rounds), 12))
        self.max_tool_calls = max(1, min(int(max_tool_calls), 64))
        self.deadline_seconds = max(1.0, min(float(deadline_seconds), 300.0))

    def run(self, generate: Callable[[list[dict[str, Any]], int], dict[str, Any]],
            initial_messages: list[dict[str, Any]], *, actor_role: str,
            approval_id: str | None = None) -> dict[str, Any]:
        if not callable(generate) or not isinstance(initial_messages, list):
            raise ToolLoopError("loop.invalid_input")
        messages = list(initial_messages)
        started = time.monotonic()
        count = 0
        for round_index in range(self.max_rounds):
            if time.monotonic() - started > self.deadline_seconds:
                raise ToolLoopError("loop.deadline_exceeded")
            response = generate(messages, round_index)
            if not isinstance(response, dict):
                raise ToolLoopError("loop.invalid_model_response")
            calls = response.get("tool_calls", [])
            if not isinstance(calls, list):
                raise ToolLoopError("loop.invalid_tool_calls")
            if not calls:
                return {"status": "completed", "response": response,
                        "rounds": round_index + 1, "tool_calls": count, "messages": messages}
            for raw in calls:
                count += 1
                if count > self.max_tool_calls:
                    raise ToolLoopError("loop.tool_call_limit")
                if time.monotonic() - started > self.deadline_seconds:
                    raise ToolLoopError("loop.deadline_exceeded")
                try:
                    normalized = self.interop.normalize_call(raw)
                    call, result = self.interop.dispatch(
                        self.execution_engine, raw, actor_role=actor_role,
                        approval_id=approval_id,
                    )
                    output = self.interop.format_result(call, result)
                except Exception:
                    raise ToolLoopError("loop.tool_dispatch_failed") from None
                messages.append({"role": "tool", "content": output})
        raise ToolLoopError("loop.round_limit")
