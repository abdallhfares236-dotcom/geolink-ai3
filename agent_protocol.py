"""Provider-neutral message and tool-call contracts for agent execution."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable


@dataclass(frozen=True)
class AgentToolSpec:
    name: str
    description: str
    input_schema: Mapping[str, Any]


@dataclass(frozen=True)
class AgentToolCall:
    id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True)
class AgentMessage:
    role: str
    content: str = ""
    tool_calls: tuple[AgentToolCall, ...] = ()
    tool_call_id: str | None = None
    name: str | None = None
    is_error: bool = False
    provider_payload: Any = None


@dataclass(frozen=True)
class AgentModelTurn:
    content: str = ""
    tool_calls: tuple[AgentToolCall, ...] = ()
    finish_reason: str | None = None
    usage: Mapping[str, int] = field(default_factory=dict)
    provider_payload: Any = None


@runtime_checkable
class AgentModelGateway(Protocol):
    MODE_PROFILES: Mapping[str, Mapping[str, Any]]

    def generate_agent_step(
        self,
        messages: Sequence[AgentMessage],
        tools: Sequence[AgentToolSpec] | None = None,
        mode: str = "متكيف",
    ) -> AgentModelTurn:
        """Return a normalized assistant turn; never execute tool handlers."""
        ...
