"""Construct trusted agent inference budget guards from reviewed pricing data."""
from __future__ import annotations

import os
from typing import Any, Mapping

from agent_inference_budget_guard import AgentInferenceBudgetGuard
from budget_ledger_backend import BudgetLedgerBackend
from provider_approval import TrustedProviderApproval
from provider_registry import ProviderRegistry
from verified_model_pricing import VerifiedModelPricingCatalog


def create_agent_inference_budget_guard(
    *,
    ledger: BudgetLedgerBackend,
    approval: TrustedProviderApproval,
    project_id: str,
    run_id: str,
    environ: Mapping[str, str] | None = None,
    provider_registry: ProviderRegistry | None = None,
    pricing_catalog: VerifiedModelPricingCatalog | None = None,
) -> AgentInferenceBudgetGuard:
    """Build the paid-inference guard; empty/stale prices keep paid inference disabled."""
    env = os.environ if environ is None else environ
    registry = provider_registry or ProviderRegistry(environ=env)
    catalog = pricing_catalog or VerifiedModelPricingCatalog(
        str(env.get("GEOLINK_MODEL_PRICING_PATH", "data/model_pricing.json"))
    )
    if not isinstance(catalog, VerifiedModelPricingCatalog):
        raise TypeError("pricing_catalog must be a VerifiedModelPricingCatalog")
    return AgentInferenceBudgetGuard(
        ledger=ledger,
        provider_registry=registry,
        approval=approval,
        project_id=project_id,
        run_id=run_id,
        quote_resolver=catalog.quote,
        settlement_resolver=catalog.settle,
    )
