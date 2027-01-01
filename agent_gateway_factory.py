"""Trusted deployment-gated model choices for GeoLink's single chat surface."""
from __future__ import annotations

import os
from typing import Mapping

from agent_provider_gateway import AgentProviderError, OpenRouterFreeAgentGateway
from model_gateway import GeminiGateway
from provider_registry import ProviderPolicyError, ProviderRegistry

LOCAL_MODEL_LABEL = "بدون Gemini (وضع محلي)"
OPENROUTER_FREE_PREFIX = "OpenRouter مجاني — "
GEMINI_DEFAULT_MODEL = "gemini-3.5-flash-lite"


def available_agent_models(
    environ: Mapping[str, str] | None = None,
    registry: ProviderRegistry | None = None,
) -> list[str]:
    env = environ if environ is not None else os.environ
    resolved = registry or ProviderRegistry(environ=env)
    options = [GEMINI_DEFAULT_MODEL, LOCAL_MODEL_LABEL]
    enabled = str(env.get("GEOLINK_ALLOW_FREE_CALLS", "")).strip().lower() == "true"
    allowed = {
        item.strip().lower()
        for item in str(env.get("GEOLINK_ALLOWED_PROVIDERS", "")).split(",")
        if item.strip()
    }
    model = str(env.get("GEOLINK_OPENROUTER_FREE_MODEL", "")).strip()
    if (
        enabled
        and "openrouter" in allowed
        and model.endswith(":free")
        and model != "explicit-model:free"
        and resolved.is_configured("openrouter")
    ):
        options.insert(1, OPENROUTER_FREE_PREFIX + model)
    return options


def create_agent_gateway(
    selection: str,
    *,
    environ: Mapping[str, str] | None = None,
    registry: ProviderRegistry | None = None,
):
    env = environ if environ is not None else __import__("os").environ
    resolved = registry or ProviderRegistry(environ=env)
    if selection == LOCAL_MODEL_LABEL:
        raise AgentProviderError("local-only selection does not create a remote model gateway")
    if selection == GEMINI_DEFAULT_MODEL:
        return GeminiGateway(model_name=selection)
    if isinstance(selection, str) and selection.startswith(OPENROUTER_FREE_PREFIX):
        model = selection[len(OPENROUTER_FREE_PREFIX):].strip()
        if selection not in available_agent_models(env, resolved):
            raise AgentProviderError("OpenRouter is not enabled by trusted deployment policy")
        try:
            resolved.select(
                "openrouter",
                allowed_providers=("openrouter",),
                allow_free_calls=True,
                model_name=model,
            )
        except ProviderPolicyError as exc:
            raise AgentProviderError(str(exc)) from None
        return OpenRouterFreeAgentGateway(model, environ=env)
    raise AgentProviderError("selected model is not enabled")


def create_governed_provider_agent_gateway(
    provider: str,
    model_name: str,
    *,
    approval,
    run_id: str,
    usage_recorder,
    budget_guard=None,
    environ: Mapping[str, str] | None = None,
    transport=None,
):
    """Construct an additional provider adapter only from task-scoped trusted policy.

    Paid providers are not added to the chat selector: callers must supply the
    exact approval and a verified-price-backed budget guard at the point of use.
    """
    from provider_neutral_agent_gateway import ProviderNeutralAgentGateway

    env = environ if environ is not None else os.environ
    return ProviderNeutralAgentGateway(
        provider,
        model_name,
        approval=approval,
        run_id=run_id,
        usage_recorder=usage_recorder,
        budget_guard=budget_guard,
        environ=env,
        transport=transport,
    )


def create_provider_fallback_agent_gateway(
    *,
    plan,
    gateway_factory,
    audit_recorder,
):
    """Create a fallback gateway only from an explicit trusted route plan.

    The caller supplies a factory that constructs each route with its own
    approval and budget guard, plus a durable recorder for every attempt.
    """
    from provider_fallback_gateway import ProviderFallbackAgentGateway

    return ProviderFallbackAgentGateway(
        plan=plan,
        gateway_factory=gateway_factory,
        audit_recorder=audit_recorder,
    )
