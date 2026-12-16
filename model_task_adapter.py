"""Adapter between validated GeoLink task contracts and ModelGateway.

The returned handler is a trusted application callable. It accepts only a serialized
TaskRequest envelope and never executes code from the task payload.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from ai_task_protocol import TaskRequest, TaskResult, validate_task_request


class ModelTaskExecutionError(RuntimeError):
    """Safe, machine-readable failure raised for queue retry/failure handling."""

    def __init__(self, error_code: str, *, retryable: bool = False) -> None:
        self.error_code = error_code
        self.retryable = retryable
        super().__init__(error_code)


def create_model_task_handler(
    gateway: Any,
    *,
    default_provider: str = "mock",
    system_prompt: str = (
        "You are a GeoLink AI task worker. Complete the requested objective clearly. "
        "Do not claim external actions or artifact creation unless they were actually performed."
    ),
    temperature: float = 0.2,
    allow_paid_calls: bool = False,
    usage_ledger: Any | None = None,
) -> Callable[[dict[str, Any], Any], dict[str, Any]]:
    """Create a trusted WorkerDispatcher handler backed by the existing ModelGateway.

    The queue payload shape is {"task_request": TaskRequest.to_dict()}.
    API keys are resolved only by ModelGateway from its configured environment;
    they are never read from or accepted through task payloads.
    """
    if usage_ledger is not None and not callable(getattr(usage_ledger, "record", None)):
        raise TypeError("usage_ledger must expose a callable record method")
    if not callable(getattr(gateway, "generate", None)):
        raise TypeError("gateway must expose a callable generate method")
    if not isinstance(default_provider, str) or not default_provider.strip():
        raise ValueError("default_provider must be a non-empty string")
    if not isinstance(allow_paid_calls, bool):
        raise ValueError("allow_paid_calls must be a boolean")
    if default_provider.strip().lower() not in {"mock", "local", "ollama"} and not allow_paid_calls:
        raise ValueError("paid default providers require allow_paid_calls=True")
    if not isinstance(system_prompt, str):
        raise ValueError("system_prompt must be a string")
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)):
        raise ValueError("temperature must be numeric")

    def handle(payload: dict[str, Any], context: Any) -> dict[str, Any]:
        if not isinstance(payload, dict) or set(payload) != {"task_request"}:
            raise ModelTaskExecutionError("task.invalid_payload")
        try:
            request = validate_task_request(payload["task_request"])
        except (TypeError, ValueError):
            raise ModelTaskExecutionError("task.invalid_request") from None
        definition = getattr(context, "definition", None)
        registered_types = getattr(definition, "task_types", None)
        if registered_types is not None and request.task_type not in registered_types:
            raise ModelTaskExecutionError("task.worker_route_mismatch")

        # ModelGateway has no cost estimator or enforceable spend ceiling yet.
        # Refuse budgeted work instead of silently pretending to enforce a budget.
        if request.budget is not None:
            raise ModelTaskExecutionError("task.budget_enforcement_unavailable")

        if request.deadline is not None:
            deadline = datetime.fromisoformat(request.deadline.replace("Z", "+00:00"))
            if deadline.astimezone(timezone.utc) <= datetime.now(timezone.utc):
                raise ModelTaskExecutionError("task.deadline_exceeded")

        provider = (request.preferred_provider or default_provider).lower()
        if provider not in {"mock", "local", "ollama"} and not allow_paid_calls:
            raise ModelTaskExecutionError("model.paid_provider_not_authorized")
        response = gateway.generate(
            prompt=request.objective,
            system_prompt=system_prompt,
            provider=provider,
            temperature=temperature,
        )
        if not isinstance(response, dict) or response.get("ok") is not True:
            retryable = isinstance(response, dict) and response.get("retryable") is True
            raise ModelTaskExecutionError("model.provider_failed", retryable=retryable)

        if usage_ledger is not None:
            try:
                usage_ledger.record(
                    event_id=request.task_id,
                    task_id=request.task_id,
                    provider=response.get("provider") if isinstance(response.get("provider"), str) else provider,
                    model=response.get("model") if isinstance(response.get("model"), str) else None,
                    input_tokens=response.get("input_tokens"),
                    output_tokens=response.get("output_tokens"),
                    total_tokens=response.get("total_tokens"),
                    latency_ms=response.get("total_latency_ms", response.get("latency_ms")),
                    is_mock=response.get("is_mock") is True,
                )
            except Exception:
                # Never retry a possibly billable provider call because accounting failed.
                raise ModelTaskExecutionError("usage.ledger_write_failed") from None

        text = response.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ModelTaskExecutionError("model.empty_response")

        result = TaskResult(
            task_id=request.task_id,
            status="completed",
            summary=text[:4000],
            provider=response.get("provider") if isinstance(response.get("provider"), str) else provider,
            is_mock=response.get("is_mock") is True,
        )
        return result.to_dict()

    return handle
