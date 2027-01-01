"""Explicit, task-scoped provider failover for agent turns.

Fallback is never inferred from a prompt or from a provider outage. A trusted
deployment must supply an ordered list of exact provider/model routes, the
matching task approval, and a durable audit recorder.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
from typing import Any, Callable, Mapping, Sequence

from agent_protocol import AgentMessage, AgentModelTurn, AgentToolSpec
from provider_approval import TrustedProviderApproval
from provider_neutral_agent_gateway import AgentProviderError

_PROVIDER = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


class ProviderFallbackError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProviderRoute:
    provider: str
    model: str

    def __post_init__(self) -> None:
        if not isinstance(self.provider, str) or not _PROVIDER.fullmatch(self.provider):
            raise ValueError("fallback provider id is invalid")
        if not isinstance(self.model, str) or not _MODEL.fullmatch(self.model):
            raise ValueError("fallback model id is invalid")


@dataclass(frozen=True)
class ProviderFallbackPlan:
    approval: TrustedProviderApproval
    run_id: str
    routes: tuple[ProviderRoute, ...]
    max_attempts: int

    def __post_init__(self) -> None:
        if not isinstance(self.approval, TrustedProviderApproval):
            raise TypeError("fallback plan requires trusted task-scoped approval")
        if not isinstance(self.run_id, str) or self.approval.task_id != self.run_id:
            raise ValueError("fallback plan task id must match the trusted approval")
        routes = tuple(self.routes)
        if not 1 <= len(routes) <= 5 or any(not isinstance(x, ProviderRoute) for x in routes):
            raise ValueError("fallback plan must contain one to five provider routes")
        if len(set(routes)) != len(routes):
            raise ValueError("fallback plan contains duplicate provider/model routes")
        if not isinstance(self.max_attempts, int) or isinstance(self.max_attempts, bool):
            raise ValueError("max_attempts must be an integer")
        if not 1 <= self.max_attempts <= len(routes):
            raise ValueError("max_attempts exceeds the approved route list")
        for route in routes:
            if route.provider not in self.approval.allowed_providers:
                raise ValueError("fallback provider is outside the task approval")
            if route.model not in self.approval.allowed_models:
                raise ValueError("fallback model is outside the task approval")
        if len(routes) > 1 and not (
            self.approval.allow_paid_calls or self.approval.allow_free_calls
        ):
            raise ValueError("fallback requires explicit provider-call approval")
        object.__setattr__(self, "routes", routes)


GatewayFactory = Callable[[ProviderRoute, ProviderFallbackPlan], Any]
AuditRecorder = Callable[[Mapping[str, Any]], Any]


class ProviderFallbackAgentGateway:
    """Try only approved routes, and only continue after classified transient errors."""

    def __init__(
        self,
        *,
        plan: ProviderFallbackPlan,
        gateway_factory: GatewayFactory,
        audit_recorder: AuditRecorder,
    ) -> None:
        if not isinstance(plan, ProviderFallbackPlan):
            raise TypeError("plan must be a ProviderFallbackPlan")
        if not callable(gateway_factory) or not callable(audit_recorder):
            raise TypeError("gateway_factory and durable audit_recorder are required")
        self.plan = plan
        self.gateway_factory = gateway_factory
        self.audit_recorder = audit_recorder

    def _audit(
        self, route: ProviderRoute, attempt: int, state: str,
        *, retryable: bool = False, status_code: int | None = None,
        error_code: str | None = None,
    ) -> None:
        event = {
            "event": "provider_fallback_route",
            "task_id": self.plan.run_id,
            "attempt": attempt,
            "provider": route.provider,
            "model": route.model,
            "state": state,
            "retryable": bool(retryable),
            "status_code": status_code,
            "error_code": error_code,
        }
        try:
            recorded = self.audit_recorder(event)
            if recorded is False:
                raise RuntimeError("audit recorder returned false")
        except Exception:
            raise ProviderFallbackError(
                "provider route audit could not be persisted; fallback stopped"
            ) from None

    def generate_agent_step(
        self,
        messages: Sequence[AgentMessage],
        tools: Sequence[AgentToolSpec] | None = None,
        mode: str = "متكيف",
    ) -> AgentModelTurn:
        if not messages or any(not isinstance(item, AgentMessage) for item in messages):
            raise ProviderFallbackError("agent messages are invalid")
        last_error: AgentProviderError | None = None
        attempted: list[dict[str, Any]] = []
        for index, route in enumerate(self.plan.routes[: self.plan.max_attempts], start=1):
            self._audit(route, index, "started")
            try:
                gateway = self.gateway_factory(route, self.plan)
                generate = getattr(gateway, "generate_agent_step", None)
                if not callable(generate):
                    raise ProviderFallbackError("provider gateway does not implement agent protocol")
                turn = generate(messages, tools=tools, mode=mode)
                if not isinstance(turn, AgentModelTurn):
                    raise ProviderFallbackError("provider gateway returned an invalid model turn")
                self._audit(route, index, "succeeded")
                metadata = {
                    "selected_provider": route.provider,
                    "selected_model": route.model,
                    "attempts": index,
                    "fallback_used": index > 1,
                    "route_history": attempted + [{
                        "provider": route.provider,
                        "model": route.model,
                        "state": "succeeded",
                    }],
                    "upstream": turn.provider_payload,
                }
                return replace(turn, provider_payload=metadata)
            except AgentProviderError as exc:
                last_error = exc
                code = f"http_{exc.status_code}" if exc.status_code is not None else (
                    "provider_connection_error" if exc.retryable else "provider_request_error"
                )
                attempted.append({
                    "provider": route.provider,
                    "model": route.model,
                    "state": "failed",
                    "error_code": code,
                })
                self._audit(
                    route, index, "failed",
                    retryable=exc.retryable,
                    status_code=exc.status_code,
                    error_code=code,
                )
                if not exc.retryable or index >= self.plan.max_attempts:
                    raise
                continue
            except ProviderFallbackError:
                raise
            except Exception:
                self._audit(route, index, "failed", error_code="gateway_internal_error")
                raise ProviderFallbackError(
                    "provider gateway failed unexpectedly; fallback stopped"
                ) from None
        if last_error is not None:
            raise last_error
        raise ProviderFallbackError("no approved provider route was attempted")
