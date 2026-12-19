"""Environment-gated model choices for the single GeoLink conversation surface."""
from __future__ import annotations
import os
from typing import Mapping
from agent_provider_gateway import AgentProviderError, ProviderNeutralAgentGateway
from provider_registry import ProviderRegistry

LOCAL_MODEL_LABEL="بدون Gemini (وضع محلي)"
OPENROUTER_FREE_PREFIX="OpenRouter مجاني — "

def _free_provider_allowed(environ:Mapping[str,str])->bool:
    enabled=str(environ.get("GEOLINK_ALLOW_FREE_CALLS","")).strip().lower()=="true"
    allowed={x.strip().lower() for x in str(environ.get("GEOLINK_ALLOWED_PROVIDERS","")).split(",") if x.strip()}
    return enabled and "openrouter" in allowed

def available_agent_models(environ:Mapping[str,str]|None=None,
                           registry:ProviderRegistry|None=None)->list[str]:
    env=os.environ if environ is None else environ
    resolved=registry or ProviderRegistry(environ=env)
    options=[LOCAL_MODEL_LABEL]
    model=str(env.get("GEOLINK_OPENROUTER_FREE_MODEL","")).strip()
    if (_free_provider_allowed(env) and model.endswith(":free")
            and model!="explicit-model:free" and resolved.is_configured("openrouter")):
        options.append(OPENROUTER_FREE_PREFIX+model)
    return options

def create_agent_gateway(selection:str, *, environ:Mapping[str,str]|None=None,
                         registry:ProviderRegistry|None=None):
    env=os.environ if environ is None else environ
    resolved=registry or ProviderRegistry(environ=env)
    if not isinstance(selection,str) or not selection.startswith(OPENROUTER_FREE_PREFIX):
        raise AgentProviderError("selected model is not an enabled agent provider")
    model=selection[len(OPENROUTER_FREE_PREFIX):].strip()
    if selection not in available_agent_models(env,resolved):
        raise AgentProviderError("provider is not enabled by trusted deployment policy")
    return ProviderNeutralAgentGateway(
        "openrouter",model,allow_free_calls=True,allowed_providers=("openrouter",),
        environ=env,
    )
