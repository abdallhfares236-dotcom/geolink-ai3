"""Governed live model/tool service joining health, routing, budgets and workers."""
from __future__ import annotations

from typing import Any, Callable, Mapping

from live_model_adapter import LiveModelToolAdapter
from model_tool_loop import ModelToolLoop
from worker_runtime import WorkerDefinition, WorkerRegistry, WorkerContext


class ModelToolServiceError(RuntimeError):
    pass


class GovernedModelToolService:
    """Select one healthy allowlisted provider, reserve budget, then run a governed tool loop.

    Provider switching is intentionally absent: once selected, a failed provider call
    fails the task rather than silently moving to a different vendor.
    """

    def __init__(
        self, *, health_service: Any, interop: Any, execution_engine: Any,
        allowed_providers: set[str], capabilities_by_provider: dict[str, set[str]],
        metrics_by_provider: dict[str, dict[str, float]],
        reserve_budget: Callable[[str, str], Any] | None = None,
        settle_budget: Callable[[Any, dict[str, Any] | None], None] | None = None,
        model_by_provider: dict[str, str] | None = None,
        environ: Mapping[str, str] | None = None,
        max_rounds: int = 5, max_tool_calls: int = 12, deadline_seconds: float = 90,
        actor_context: Callable[[WorkerContext, dict[str, Any]], tuple[str | None, str | None]] | None = None,
    ):
        if not isinstance(allowed_providers, set) or not allowed_providers:
            raise ValueError("an explicit non-empty provider allowlist is required")
        if reserve_budget is not None and not callable(reserve_budget):
            raise TypeError("reserve_budget must be a trusted callable")
        if settle_budget is not None and not callable(settle_budget):
            raise TypeError("settle_budget must be callable")
        if not callable(getattr(health_service, "probe", None)) or not callable(
            getattr(health_service, "choose_route", None)
        ):
            raise TypeError("health_service must expose probe and choose_route")
        self.health_service = health_service
        self.interop = interop
        self.execution_engine = execution_engine
        self.allowed_providers = set(allowed_providers)
        self.capabilities_by_provider = capabilities_by_provider
        self.metrics_by_provider = metrics_by_provider
        self.reserve_budget = reserve_budget
        self.settle_budget = settle_budget
        self.model_by_provider = dict(model_by_provider or {})
        self.environ = environ
        self.max_rounds = max_rounds
        self.max_tool_calls = max_tool_calls
        self.deadline_seconds = deadline_seconds
        self.actor_context = actor_context

    def execute(self, messages: list[dict[str, Any]], *, actor_role: str,
                preferred_provider: str | None = None,
                required_capabilities: set[str] | None = None,
                budget_available: bool = True,
                approval_request_id: str | None = None,
                actor_id: str | None = None,
                idempotency_namespace: str | None = None,
                lease_guard: Callable[[], None] | None = None,
                allowed_providers_override: set[str] | None = None,
                budget_already_reserved: bool = False,
                trusted_approval: Any | None = None) -> dict[str, Any]:
        if not isinstance(messages, list) or not messages or not isinstance(actor_role, str):
            raise ModelToolServiceError("model_tool.invalid_input")
        candidates = set(self.allowed_providers)
        if allowed_providers_override is not None:
            if not isinstance(allowed_providers_override, set) or not allowed_providers_override.issubset(candidates):
                raise ModelToolServiceError("model_tool.approval_provider_scope_invalid")
            candidates.intersection_update(allowed_providers_override)
        from provider_approval import TrustedProviderApproval
        if trusted_approval is not None and not isinstance(trusted_approval, TrustedProviderApproval):
            raise ModelToolServiceError("model_tool.invalid_trusted_approval")
        if trusted_approval is None or not trusted_approval.allow_paid_calls:
            candidates.intersection_update({"ollama"})
        else:
            candidates = (candidates.intersection(trusted_approval.allowed_providers)
                          | candidates.intersection({"ollama"}))
        if not candidates:
            raise ModelToolServiceError("model_tool.no_approved_provider")
        if preferred_provider is not None:
            if preferred_provider not in candidates:
                raise ModelToolServiceError("model_tool.provider_not_allowlisted")
            candidates = {preferred_provider}
        if not isinstance(budget_available, bool) or not budget_available:
            raise ModelToolServiceError("model_tool.budget_denied")

        adapters = {}
        for candidate in sorted(candidates):
            try:
                self.health_service.probe(candidate)
                if candidate not in self.metrics_by_provider:
                    continue
                adapters[candidate] = LiveModelToolAdapter(
                    candidate, self.interop, model=self.model_by_provider.get(candidate),
                    environ=self.environ, allow_live=True, allowed_providers={candidate},
                    timeout_seconds=min(float(self.deadline_seconds), 60.0),
                )
            except Exception:
                # Unconfigured or unreachable candidates are excluded before scoring.
                continue
        metrics = {provider: self.metrics_by_provider[provider] for provider in adapters}
        if not metrics:
            raise ModelToolServiceError("model_tool.no_routing_metrics_or_healthy_provider")
        try:
            selected = self.health_service.choose_route(
                metrics, allowed_providers=candidates,
                required_capabilities=set(required_capabilities or {"text"}),
                capabilities_by_provider=self.capabilities_by_provider,
                budget_available=True,
            )
        except Exception:
            raise ModelToolServiceError("model_tool.no_healthy_authorized_provider") from None

        provider = selected.provider_id
        if provider != "ollama":
            from provider_approval import TrustedProviderApproval
            if (not isinstance(trusted_approval, TrustedProviderApproval)
                    or not trusted_approval.allow_paid_calls
                    or provider not in trusted_approval.allowed_providers):
                raise ModelToolServiceError("model_tool.provider_approval_required")
        adapter = adapters[provider]
        model = adapter.model

        if budget_already_reserved:
            reservation = {"reserved_by": "trusted_budgeted_model_task_adapter"}
        else:
            if self.reserve_budget is None:
                raise ModelToolServiceError("model_tool.budget_reservation_unavailable")
            try:
                reservation = self.reserve_budget(provider, adapter.model)
            except Exception:
                raise ModelToolServiceError("model_tool.budget_reservation_failed") from None
            if reservation is None or reservation is False or reservation == "":
                raise ModelToolServiceError("model_tool.budget_denied")

        outcome = None
        try:
            outcome = ModelToolLoop(
                self.interop, self.execution_engine,
                max_rounds=self.max_rounds, max_tool_calls=self.max_tool_calls,
                deadline_seconds=self.deadline_seconds,
            ).run(
                adapter, messages, actor_role=actor_role,
                approval_request_id=approval_request_id, actor_id=actor_id,
                idempotency_namespace=idempotency_namespace, lease_guard=lease_guard,
            )
            return {"status": outcome["status"], "provider": provider, "model": adapter.model,
                    "budget_reserved": True, "result": outcome}
        except Exception:
            raise ModelToolServiceError("model_tool.execution_failed") from None
        finally:
            if self.settle_budget is not None and not budget_already_reserved:
                try:
                    self.settle_budget(reservation, outcome)
                except Exception:
                    if outcome is not None:
                        outcome["budget_settlement_warning"] = "manual_budget_reconciliation_required"

    def register_budgeted_worker(
        self, workers: WorkerRegistry, *, ledger: Any, provider_registry: Any,
        quote_resolver: Callable[[Any, str], Mapping[str, Any]],
        settlement_resolver: Callable[[Any, str, Mapping[str, Any]], Mapping[str, Any]],
        trusted_approval: Any | None = None,
        trusted_approval_resolver: Callable[[Any], Any | None] | None = None,
        worker_id: str = "budgeted-model-tool-worker",
        task_type: str = "model.tool",
        name: str = "Budgeted governed model tool worker",
        role: str = "researcher",
    ) -> None:
        """Register this service behind the existing trusted approval + budget ledger gate."""
        from ai_task_protocol import validate_task_request
        from budgeted_model_task_adapter import create_budgeted_model_task_handler
        from model_task_adapter import ModelTaskExecutionError
        from provider_approval import TrustedProviderApproval

        if not isinstance(workers, WorkerRegistry):
            raise TypeError("workers must be a WorkerRegistry")
        if trusted_approval is not None and not isinstance(trusted_approval, TrustedProviderApproval):
            raise TypeError("trusted_approval must be a TrustedProviderApproval")
        if trusted_approval_resolver is not None and not callable(trusted_approval_resolver):
            raise TypeError("trusted_approval_resolver must be callable")

        def inner(payload: dict[str, Any], context: WorkerContext) -> dict[str, Any]:
            request = validate_task_request(payload["task_request"])
            approval = getattr(context, "_geolink_approval", None)
            allowed = None
            if isinstance(approval, TrustedProviderApproval):
                allowed = set(approval.allowed_providers).intersection(self.allowed_providers)
                if "ollama" in self.allowed_providers:
                    allowed.add("ollama")
            if self.actor_context is not None:
                approval_request_id, actor_id = self.actor_context(context, payload)
            else:
                approval_request_id = actor_id = None
            return self.execute(
                [{"role": "user", "content": request.objective}],
                actor_role=context.definition.role,
                preferred_provider=getattr(context, "_geolink_selected_provider", None) or request.preferred_provider,
                required_capabilities=set(request.requested_capabilities or ("text",)),
                approval_request_id=approval_request_id,
                actor_id=actor_id,
                idempotency_namespace=context.job_id,
                lease_guard=context.ensure_lease,
                allowed_providers_override=allowed,
                budget_already_reserved=True,
                trusted_approval=approval,
            )

        def select_provider(request: Any, approval: Any | None) -> str:
            candidates = set(self.allowed_providers)
            if approval is not None:
                if not approval.allow_paid_calls:
                    candidates.intersection_update({"ollama"})
                else:
                    candidates = (candidates.intersection(set(approval.allowed_providers))
                                  | candidates.intersection({"ollama"}))
            else:
                candidates.intersection_update({"ollama"})
            healthy_metrics = {}
            for candidate in sorted(candidates):
                capability = provider_registry.get(candidate)
                if capability is None:
                    continue
                if capability.requires_credential and (
                    approval is None or not approval.allow_paid_calls
                    or candidate not in approval.allowed_providers
                ):
                    continue
                try:
                    self.health_service.probe(candidate)
                    if candidate not in self.metrics_by_provider:
                        continue
                    LiveModelToolAdapter(
                        candidate, self.interop, model=self.model_by_provider.get(candidate),
                        environ=self.environ, allow_live=True, allowed_providers={candidate},
                    )
                    healthy_metrics[candidate] = self.metrics_by_provider[candidate]
                except Exception:
                    continue
            if not healthy_metrics:
                raise ModelTaskExecutionError("model.no_approved_healthy_provider")
            try:
                selected = self.health_service.choose_route(
                    healthy_metrics, allowed_providers=set(healthy_metrics),
                    required_capabilities=set(request.requested_capabilities or ("text",)),
                    capabilities_by_provider=self.capabilities_by_provider,
                    budget_available=True,
                )
            except Exception:
                raise ModelTaskExecutionError("model.provider_selection_failed") from None
            return selected.provider_id

        def preflight_quote(request: Any, provider: str) -> Mapping[str, Any]:
            if provider not in self.allowed_providers:
                raise ModelTaskExecutionError("model.provider_not_allowlisted")
            self.health_service.probe(provider)
            metrics = self.metrics_by_provider.get(provider)
            if metrics is None:
                raise ModelTaskExecutionError("model.provider_metrics_unavailable")
            try:
                self.health_service.choose_route(
                    {provider: metrics}, allowed_providers={provider},
                    required_capabilities=set(request.requested_capabilities or ("text",)),
                    capabilities_by_provider=self.capabilities_by_provider,
                    budget_available=True,
                )
                LiveModelToolAdapter(
                    provider, self.interop, model=self.model_by_provider.get(provider),
                    environ=self.environ, allow_live=True, allowed_providers={provider},
                )
            except Exception:
                raise ModelTaskExecutionError("model.provider_preflight_denied") from None
            return quote_resolver(request, provider)

        budgeted_handler = create_budgeted_model_task_handler(
            inner, ledger=ledger, provider_registry=provider_registry,
            trusted_approval=trusted_approval,
            trusted_approval_resolver=trusted_approval_resolver,
            quote_resolver=preflight_quote,
            settlement_resolver=settlement_resolver,
            provider_selector=select_provider,
        )
        workers.register(
            WorkerDefinition(worker_id, name, role, (task_type,),
                             ("live_model_tool_loop", "provider_routing", "budget_reserved"), "mock"),
            budgeted_handler,
        )

    @staticmethod
    def _required_capabilities(value: Any) -> set[str]:
        if not isinstance(value, (list, tuple, set, frozenset)) or any(
            not isinstance(item, str) or not item.strip() for item in value
        ):
            raise ModelToolServiceError("model_tool.invalid_required_capabilities")
        return set(value)

    def register_worker(self, workers: WorkerRegistry, *, worker_id: str = "model-tool-worker",
                        task_type: str = "model.tool", name: str = "Governed model tool worker",
                        role: str = "researcher") -> None:
        if not self.allowed_providers.issubset({"ollama"}):
            raise ValueError("paid providers must use register_budgeted_worker with trusted approval")
        if not isinstance(workers, WorkerRegistry):
            raise TypeError("workers must be a WorkerRegistry")

        def handler(payload: dict[str, Any], context: WorkerContext) -> dict[str, Any]:
            context.ensure_lease()
            if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
                raise ModelToolServiceError("model_tool.invalid_worker_payload")
            approval_request_id = actor_id = None
            if self.actor_context is not None:
                approval_request_id, actor_id = self.actor_context(context, payload)
            result = self.execute(
                payload["messages"], actor_role=context.definition.role,
                preferred_provider=payload.get("preferred_provider"),
                required_capabilities=self._required_capabilities(payload.get("required_capabilities", ["text"])),
                approval_request_id=approval_request_id, actor_id=actor_id,
                idempotency_namespace=context.job_id, lease_guard=context.ensure_lease,
            )
            context.ensure_lease()
            return result

        workers.register(
            WorkerDefinition(worker_id, name, role, (task_type,),
                             ("live_model_tool_loop", "provider_routing"), "mock"),
            handler,
        )
