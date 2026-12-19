"""Deployment-governed local/free/paid provider routing for the unified agent runtime."""
from __future__ import annotations
import json, os, re
from typing import Mapping
from agent_provider_gateway import AgentProviderError, ProviderNeutralAgentGateway
from provider_registry import ProviderRegistry
from provider_approval import TrustedProviderApproval
from agent_inference_budget_guard import AgentInferenceBudgetGuard
from verified_model_pricing import VerifiedModelPricingCatalog, PricingCatalogError
from budget_ledger_factory import create_budget_ledger_from_environment

LOCAL_MODEL_LABEL="بدون Gemini (وضع محلي)"
OPENROUTER_FREE_PREFIX="OpenRouter مجاني — "
PAID_MODEL_PREFIX="مدفوع بموافقة وميزانية — "
_ID=re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")

def _free_provider_allowed(env:Mapping[str,str])->bool:
    enabled=str(env.get("GEOLINK_ALLOW_FREE_CALLS","")).strip().lower()=="true"
    allowed={x.strip().lower() for x in str(env.get("GEOLINK_ALLOWED_PROVIDERS","")).split(",") if x.strip()}
    return enabled and "openrouter" in allowed

def _positive_minor(env:Mapping[str,str],key:str)->int|None:
    raw=str(env.get(key,"")).strip()
    if not raw or not raw.isdigit():return None
    value=int(raw)
    return value if 0<value<=9_000_000_000_000_000_000 else None

def _trusted_paid_context(env:Mapping[str,str],registry:ProviderRegistry,project_id:str|None,run_id:str|None):
    if str(env.get("GEOLINK_ALLOW_PAID_CALLS","")).strip().lower()!="true":return None
    if not isinstance(project_id,str) or not _ID.fullmatch(project_id):return None
    if not isinstance(run_id,str) or not _ID.fullmatch(run_id):return None
    project_limit=_positive_minor(env,"GEOLINK_PROJECT_BUDGET_MINOR")
    run_limit=_positive_minor(env,"GEOLINK_RUN_BUDGET_MINOR")
    policy_ref=str(env.get("GEOLINK_BUDGET_POLICY_REF","")).strip()
    if project_limit is None or run_limit is None or not _ID.fullmatch(policy_ref):return None
    try:
        raw=json.loads(str(env.get("GEOLINK_PROVIDER_APPROVAL_JSON","")))
        required={"approval_id","task_id","approved_by","allowed_providers","allowed_models"}
        if not isinstance(raw,dict) or set(raw)!=required:return None
        approval=TrustedProviderApproval(
            approval_id=raw["approval_id"],task_id=raw["task_id"],approved_by=raw["approved_by"],
            allowed_providers=frozenset(raw["allowed_providers"]),allow_paid_calls=True,
            allowed_models=frozenset(raw["allowed_models"]),allow_free_calls=False)
    except (ValueError,TypeError,KeyError,json.JSONDecodeError):
        return None
    if approval.task_id!=run_id:return None
    deployment={x.strip().lower() for x in str(env.get("GEOLINK_ALLOWED_PROVIDERS","")).split(",") if x.strip()}
    if not approval.allowed_providers or not approval.allowed_providers.issubset(deployment):return None
    try:catalog=VerifiedModelPricingCatalog(str(env.get("GEOLINK_MODEL_PRICING_PATH","data/model_pricing.json")))
    except (PricingCatalogError,ValueError):return None
    currency=str(env.get("GEOLINK_BUDGET_CURRENCY","USD")).strip().upper()
    if not re.fullmatch(r"[A-Z]{3}",currency):return None
    available=[]
    for item in catalog.entries.values():
        if item["provider"] not in approval.allowed_providers or item["model"] not in approval.allowed_models:continue
        if item["currency"]!=currency or not registry.is_configured(item["provider"]):continue
        try:catalog._active_entry(item["provider"],item["model"])
        except PricingCatalogError:continue
        available.append((item["provider"],item["model"]))
    return (approval,catalog,project_limit,run_limit,policy_ref,currency,available) if available else None

def available_agent_models(environ:Mapping[str,str]|None=None,registry:ProviderRegistry|None=None,
                           *,project_id:str|None=None,run_id:str|None=None)->list[str]:
    env=os.environ if environ is None else environ
    resolved=registry or ProviderRegistry(environ=env)
    options=[LOCAL_MODEL_LABEL]
    model=str(env.get("GEOLINK_OPENROUTER_FREE_MODEL","")).strip()
    if (_free_provider_allowed(env) and model.endswith(":free") and model!="explicit-model:free"
            and resolved.is_configured("openrouter")):
        options.append(OPENROUTER_FREE_PREFIX+model)
    paid=_trusted_paid_context(env,resolved,project_id,run_id)
    if paid:
        options.extend(PAID_MODEL_PREFIX+provider+"/"+model for provider,model in paid[6])
    return options

def create_agent_gateway(selection:str,*,environ:Mapping[str,str]|None=None,
                         registry:ProviderRegistry|None=None,project_id:str|None=None,
                         run_id:str|None=None):
    env=os.environ if environ is None else environ
    resolved=registry or ProviderRegistry(environ=env)
    if isinstance(selection,str) and selection.startswith(OPENROUTER_FREE_PREFIX):
        model=selection[len(OPENROUTER_FREE_PREFIX):].strip()
        if selection not in available_agent_models(env,resolved,project_id=project_id,run_id=run_id):
            raise AgentProviderError("free provider is not enabled by trusted deployment policy")
        return ProviderNeutralAgentGateway("openrouter",model,allow_free_calls=True,
            allowed_providers=("openrouter",),environ=env)
    if not isinstance(selection,str) or not selection.startswith(PAID_MODEL_PREFIX):
        raise AgentProviderError("selected model is not an enabled agent provider")
    identity=selection[len(PAID_MODEL_PREFIX):]
    if "/" not in identity:raise AgentProviderError("paid model selection is malformed")
    provider,model=identity.split("/",1)
    if selection not in available_agent_models(env,resolved,project_id=project_id,run_id=run_id):
        raise AgentProviderError("paid model lacks exact trusted approval, verified price, or project/run budget")
    paid=_trusted_paid_context(env,resolved,project_id,run_id)
    if paid is None or not isinstance(project_id,str) or not isinstance(run_id,str):
        raise AgentProviderError("paid inference is fail-closed")
    approval,catalog,project_limit,run_limit,policy_ref,currency,_=paid
    ledger=create_budget_ledger_from_environment(env)
    ledger.configure_budget(scope_type="project",scope_id=project_id,limit_minor=project_limit,
        currency=currency,policy_ref=policy_ref)
    ledger.configure_budget(scope_type="run",scope_id=run_id,limit_minor=run_limit,
        currency=currency,policy_ref=policy_ref)
    guard=AgentInferenceBudgetGuard(ledger=ledger,provider_registry=resolved,approval=approval,
        project_id=project_id,run_id=run_id,quote_resolver=catalog.quote,
        settlement_resolver=catalog.settle)
    return ProviderNeutralAgentGateway(provider,model,budget_guard=guard,allow_free_calls=False,
        allowed_providers=tuple(approval.allowed_providers),environ=env)
