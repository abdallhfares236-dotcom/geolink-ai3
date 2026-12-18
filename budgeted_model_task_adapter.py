"""Budget gate for trusted paid model-task execution.

A trusted quote is reserved before a paid call. Settlement is sourced from a
trusted billing/usage resolver after success. Ambiguous outcomes remain reserved
and are never automatically retried by this adapter.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Callable, Mapping

from ai_task_protocol import validate_task_request
from budget_ledger_backend import BudgetLedgerBackend
from model_task_adapter import ModelTaskExecutionError, _with_trusted_approval_context
from provider_approval import TrustedProviderApproval
from provider_registry import ProviderPolicyError, ProviderRegistry

QuoteResolver = Callable[[Any, str], Mapping[str, Any]]
SettlementResolver = Callable[[Any, str, Mapping[str, Any]], Mapping[str, Any]]
ProviderSelector = Callable[[Any, TrustedProviderApproval | None], str]


def create_budgeted_model_task_handler(
    handler: Callable[[dict[str, Any], Any], dict[str, Any]],
    *,
    ledger: BudgetLedgerBackend,
    provider_registry: ProviderRegistry,
    trusted_approval: TrustedProviderApproval | None = None,
    trusted_approval_resolver: Callable[[Any], TrustedProviderApproval | None] | None = None,
    quote_resolver: QuoteResolver,
    settlement_resolver: SettlementResolver,
    provider_selector: ProviderSelector | None = None,
) -> Callable[[dict[str, Any], Any], dict[str, Any]]:
    """Wrap a model handler with trusted, per-task budget reservation/settlement.

    The resolver callbacks are application-owned trusted dependencies, never task
    payload fields. Paid execution requires a project budget and a trusted quote.
    """
    if not callable(handler):
        raise TypeError("handler must be callable")
    required_ledger_methods = ("configure_budget", "reserve", "settle", "release", "summary")
    if any(not callable(getattr(ledger, name, None)) for name in required_ledger_methods):
        raise TypeError("ledger must implement the BudgetLedgerBackend contract")
    if not isinstance(provider_registry, ProviderRegistry):
        raise TypeError("provider_registry must be a ProviderRegistry")
    if trusted_approval is not None and trusted_approval_resolver is not None:
        raise ValueError("supply trusted_approval or trusted_approval_resolver, not both")
    if trusted_approval is None and trusted_approval_resolver is None:
        raise ValueError("trusted task approval or an approval resolver is required")
    if trusted_approval is not None and not isinstance(trusted_approval, TrustedProviderApproval):
        raise TypeError("trusted_approval must be a TrustedProviderApproval")
    if trusted_approval_resolver is not None and not callable(trusted_approval_resolver):
        raise TypeError("trusted_approval_resolver must be callable")
    if not callable(quote_resolver) or not callable(settlement_resolver):
        raise TypeError("trusted quote and settlement resolvers are required")
    if provider_selector is not None and not callable(provider_selector):
        raise TypeError("provider_selector must be callable")

    def handle(payload: dict[str, Any], context: Any) -> dict[str, Any]:
        if not isinstance(payload, dict) or set(payload) != {"task_request"}:
            raise ModelTaskExecutionError("task.invalid_payload")
        try:
            request = validate_task_request(payload["task_request"])
        except (TypeError, ValueError):
            raise ModelTaskExecutionError("task.invalid_request") from None

        approval = trusted_approval
        if trusted_approval_resolver is not None:
            try:
                approval = trusted_approval_resolver(request)
            except Exception:
                raise ModelTaskExecutionError("model.provider_approval_unavailable") from None
        if approval is not None and not isinstance(approval, TrustedProviderApproval):
            raise ModelTaskExecutionError("model.provider_approval_invalid")
        if approval is not None and request.task_id != approval.task_id:
            raise ModelTaskExecutionError("model.provider_approval_task_mismatch")
        if request.preferred_provider is not None:
            provider = request.preferred_provider.strip().lower()
        elif provider_selector is not None:
            try:
                provider = provider_selector(request, approval)
            except ModelTaskExecutionError:
                raise
            except Exception:
                raise ModelTaskExecutionError("model.provider_selection_failed") from None
        else:
            raise ModelTaskExecutionError("task.explicit_provider_required")
        if not isinstance(provider, str) or not provider.strip():
            raise ModelTaskExecutionError("model.provider_selection_failed")
        provider = provider.strip().lower()
        try:
            selected = provider_registry.select(
                provider,
                allowed_providers=(set(approval.allowed_providers) | {"ollama"}) if approval is not None else None,
                allow_paid_calls=bool(approval and approval.allow_paid_calls),
                allow_free_calls=bool(approval and approval.allow_free_calls),
                model_name=request.model_name,
            )
        except ProviderPolicyError:
            raise ModelTaskExecutionError("model.provider_policy_denied") from None

        # Local/mock execution does not need approval or a monetary reservation.
        resolved_context = _with_trusted_approval_context(context, approval, selected.provider_id)
        if not selected.requires_budget:
            # Explicitly approved free-only providers do not reserve monetary budget.
            return handler(payload, resolved_context)
        if approval is None:
            raise ModelTaskExecutionError("model.provider_approval_missing")

        if not approval.allow_paid_calls or provider not in approval.allowed_providers:
            raise ModelTaskExecutionError("model.paid_provider_not_authorized")
        if not request.project_id:
            raise ModelTaskExecutionError("budget.project_scope_required")
        if request.budget is not None:
            # The legacy float field is not a trusted quote or currency amount.
            raise ModelTaskExecutionError("budget.use_trusted_quote_policy")

        try:
            quote = quote_resolver(request, selected.provider_id)
        except Exception:
            raise ModelTaskExecutionError("budget.quote_unavailable") from None
        if not isinstance(quote, Mapping) or set(quote) != {"amount_minor", "currency", "quote_ref"}:
            raise ModelTaskExecutionError("budget.invalid_trusted_quote")
        amount = quote["amount_minor"]
        currency = quote["currency"]
        quote_ref = quote["quote_ref"]
        if (not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0
                or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
                or not isinstance(quote_ref, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}", quote_ref)):
            raise ModelTaskExecutionError("budget.invalid_trusted_quote")

        reservation_id = "rsv-" + hashlib.sha256(
            f"{request.task_id}:{quote_ref}".encode("utf-8")
        ).hexdigest()[:32]
        try:
            ledger.reserve(
                reservation_id=reservation_id,
                task_id=request.task_id,
                scopes={"project": request.project_id, "run": request.task_id},
                amount_minor=amount,
                currency=currency,
                quote_ref=quote_ref,
            )
        except Exception:
            # No provider request has been sent yet; fail closed before execution.
            raise ModelTaskExecutionError("budget.reservation_denied") from None

        # Once the request is sent, any unexpected exception is ambiguous: keep the
        # reservation and make the queue outcome non-retryable to avoid duplicate billing.
        try:
            result = handler(payload, resolved_context)
        except ModelTaskExecutionError:
            raise
        except Exception:
            raise ModelTaskExecutionError(
                "model.provider_outcome_ambiguous", retryable=False
            ) from None

        if not isinstance(result, dict) or result.get("status") != "completed":
            raise ModelTaskExecutionError("model.provider_outcome_ambiguous", retryable=False)

        try:
            settlement = settlement_resolver(request, selected.provider_id, result)
        except Exception:
            raise ModelTaskExecutionError("budget.settlement_pending", retryable=False) from None
        if not isinstance(settlement, Mapping) or set(settlement) != {"actual_minor", "settlement_ref"}:
            raise ModelTaskExecutionError("budget.invalid_settlement", retryable=False)
        actual = settlement["actual_minor"]
        settlement_ref = settlement["settlement_ref"]
        if (not isinstance(actual, int) or isinstance(actual, bool) or actual < 0
                or not isinstance(settlement_ref, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}", settlement_ref)):
            raise ModelTaskExecutionError("budget.invalid_settlement", retryable=False)
        try:
            ledger.settle(
                reservation_id, actual_minor=actual, settlement_ref=settlement_ref
            )
        except Exception:
            # The provider already completed. Never let a ledger/storage exception
            # turn this into an automatically retryable paid task.
            raise ModelTaskExecutionError("budget.settlement_pending", retryable=False) from None
        return result

    return handle
