"""Trusted budget guard for provider-neutral agent inference turns.

Paid model calls require an exact task-scoped approval, a verified quote,
an atomic reservation, and trusted settlement. Ambiguous responses remain
reserved for reconciliation.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping, Sequence
from uuid import uuid4

from budget_ledger_backend import BudgetLedgerBackend
from provider_approval import TrustedProviderApproval
from provider_registry import ProviderPolicyError, ProviderRegistry

QuoteResolver = Callable[[str, str, Sequence[Any], int], Mapping[str, Any]]
SettlementResolver = Callable[[str, str, Mapping[str, int], Mapping[str, Any]], Mapping[str, Any]]
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")


class AgentInferenceBudgetGuard:
    """Atomic per-turn project/run reservations using trusted pricing callbacks."""

    def __init__(
        self,
        *,
        ledger: BudgetLedgerBackend,
        provider_registry: ProviderRegistry,
        approval: TrustedProviderApproval,
        project_id: str,
        run_id: str,
        quote_resolver: QuoteResolver,
        settlement_resolver: SettlementResolver,
    ) -> None:
        methods = ("configure_budget", "reserve", "settle", "release", "summary")
        if any(not callable(getattr(ledger, name, None)) for name in methods):
            raise TypeError("ledger must implement BudgetLedgerBackend")
        if not isinstance(provider_registry, ProviderRegistry):
            raise TypeError("provider_registry must be ProviderRegistry")
        if not isinstance(approval, TrustedProviderApproval):
            raise TypeError("approval must be trusted deployment-injected approval")
        if not isinstance(project_id, str) or not _ID.fullmatch(project_id):
            raise ValueError("project_id is invalid")
        if not isinstance(run_id, str) or not _ID.fullmatch(run_id):
            raise ValueError("run_id is invalid")
        if approval.task_id != run_id:
            raise ValueError("approval task_id must match the run id")
        if not approval.allow_paid_calls or not approval.allowed_providers:
            raise ValueError("explicit paid-provider approval is required")
        if not callable(quote_resolver) or not callable(settlement_resolver):
            raise TypeError("trusted quote and settlement resolvers are required")
        self.ledger = ledger
        self.registry = provider_registry
        self.approval = approval
        self.project_id = project_id
        self.run_id = run_id
        self.quote_resolver = quote_resolver
        self.settlement_resolver = settlement_resolver

    def reserve(
        self, *, provider: str, model: str, messages: Sequence[Any],
        max_output_tokens: int,
    ) -> dict[str, Any]:
        if (
            not isinstance(provider, str) or not isinstance(model, str)
            or not isinstance(messages, (list, tuple)) or not messages
            or isinstance(max_output_tokens, bool)
            or not isinstance(max_output_tokens, int)
            or not 1 <= max_output_tokens <= 32768
        ):
            raise ValueError("invalid model reservation request")
        if provider not in self.approval.allowed_providers:
            raise PermissionError("provider is not in the trusted approval allowlist")
        if model not in self.approval.allowed_models:
            raise PermissionError("model is not in the trusted approval allowlist")
        try:
            self.registry.select(
                provider,
                allowed_providers=self.approval.allowed_providers,
                allow_paid_calls=self.approval.allow_paid_calls,
                allow_free_calls=self.approval.allow_free_calls,
                model_name=model,
            )
        except ProviderPolicyError:
            raise PermissionError("provider policy denied the model request") from None
        quote = self.quote_resolver(provider, model, messages, max_output_tokens)
        if not isinstance(quote, Mapping) or set(quote) != {
            "amount_minor", "currency", "quote_ref"
        }:
            raise ValueError("trusted pricing quote is missing or malformed")
        amount, currency, quote_ref = (
            quote["amount_minor"], quote["currency"], quote["quote_ref"]
        )
        if (
            not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0
            or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
            or not isinstance(quote_ref, str) or not _ID.fullmatch(quote_ref)
        ):
            raise ValueError("trusted pricing quote failed validation")
        reservation_id = "agent-rsv-" + uuid4().hex
        record = self.ledger.reserve(
            reservation_id=reservation_id,
            task_id=self.run_id,
            scopes={"project": self.project_id, "run": self.run_id},
            amount_minor=amount,
            currency=currency,
            quote_ref=quote_ref,
        )
        return {
            "reservation_id": reservation_id,
            "provider": provider,
            "model": model,
            "quote_ref": quote_ref,
            "amount_minor": amount,
            "currency": currency,
            "ledger_state": record.get("state"),
        }

    def settle(
        self, reservation: Mapping[str, Any], *, usage: Mapping[str, int],
        provider: str, model: str,
    ) -> dict[str, Any]:
        required = {
            "reservation_id", "provider", "model", "quote_ref",
            "amount_minor", "currency", "ledger_state",
        }
        if not isinstance(reservation, Mapping) or set(reservation) != required:
            raise ValueError("reservation handle is invalid")
        if reservation["provider"] != provider or reservation["model"] != model:
            raise PermissionError("settlement does not match reserved provider/model")
        if not isinstance(usage, Mapping):
            raise ValueError("normalized token usage is required")
        settlement = self.settlement_resolver(provider, model, usage, reservation)
        if not isinstance(settlement, Mapping) or set(settlement) != {
            "actual_minor", "settlement_ref"
        }:
            raise ValueError("trusted settlement result is malformed")
        actual, ref = settlement["actual_minor"], settlement["settlement_ref"]
        if (
            not isinstance(actual, int) or isinstance(actual, bool) or actual < 0
            or not isinstance(ref, str) or not _ID.fullmatch(ref)
        ):
            raise ValueError("trusted settlement result failed validation")
        return self.ledger.settle(
            reservation["reservation_id"],
            actual_minor=actual,
            settlement_ref=ref,
        )

    def release(self, reservation: Mapping[str, Any]) -> dict[str, Any]:
        if (
            not isinstance(reservation, Mapping)
            or not isinstance(reservation.get("reservation_id"), str)
        ):
            raise ValueError("reservation handle is invalid")
        return self.ledger.release(
            reservation["reservation_id"],
            reason_code="agent_provider_no_response",
        )
