import pytest
from budget_ledger import BudgetLedger, BudgetUnavailable
from provider_approval import TrustedProviderApproval
from provider_registry import ProviderRegistry
from agent_inference_budget_guard import AgentInferenceBudgetGuard

def setup_guard(tmp_path, *, limit=1000):
    ledger=BudgetLedger(str(tmp_path/"budgets.sqlite3"))
    ledger.configure_budget(scope_type="project",scope_id="project-a",limit_minor=limit,currency="USD",policy_ref="policy-v1")
    ledger.configure_budget(scope_type="run",scope_id="run-a",limit_minor=limit,currency="USD",policy_ref="policy-v1")
    approval=TrustedProviderApproval(
        approval_id="approval-a",task_id="run-a",approved_by="admin-a",
        allowed_providers=frozenset({"openai"}),allow_paid_calls=True,
        allowed_models=frozenset({"gpt-test"}),
    )
    quotes=[]
    def quote(provider,model,messages,max_output_tokens):
        quotes.append((provider,model,len(messages),max_output_tokens))
        return {"amount_minor":200,"currency":"USD","quote_ref":"trusted-quote-v1"}
    def settle(provider,model,usage,reservation):
        return {"actual_minor":75,"settlement_ref":"trusted-settlement-v1"}
    guard=AgentInferenceBudgetGuard(
        ledger=ledger,provider_registry=ProviderRegistry(environ={"OPENAI_API_KEY":"present"}),
        approval=approval,project_id="project-a",run_id="run-a",
        quote_resolver=quote,settlement_resolver=settle,
    )
    return guard,ledger,quotes

def test_agent_budget_guard_reserves_and_settles_project_and_run(tmp_path):
    guard,ledger,quotes=setup_guard(tmp_path)
    reservation=guard.reserve(provider="openai",model="gpt-test",messages=[{"role":"user"}],max_output_tokens=2048)
    assert reservation["amount_minor"]==200
    assert ledger.summary(scope_type="project",scope_id="project-a")["reserved_minor"]==200
    result=guard.settle(reservation,usage={"input_tokens":20,"output_tokens":10},provider="openai",model="gpt-test")
    assert result["state"]=="settled"
    assert ledger.summary(scope_type="project",scope_id="project-a")["spent_minor"]==75
    assert ledger.summary(scope_type="run",scope_id="run-a")["reserved_minor"]==0
    assert quotes==[("openai","gpt-test",1,2048)]

def test_agent_budget_guard_releases_only_explicit_no_response_reservation(tmp_path):
    guard,ledger,_=setup_guard(tmp_path)
    reservation=guard.reserve(provider="openai",model="gpt-test",messages=[{"role":"user"}],max_output_tokens=100)
    released=guard.release(reservation)
    assert released["state"]=="released"
    assert ledger.summary(scope_type="project",scope_id="project-a")["reserved_minor"]==0
    assert ledger.summary(scope_type="project",scope_id="project-a")["spent_minor"]==0

def test_agent_budget_guard_fails_closed_without_configured_project_or_run_budget(tmp_path):
    ledger=BudgetLedger(str(tmp_path/"empty.sqlite3"))
    approval=TrustedProviderApproval("approval-a","run-a","admin-a",frozenset({"openai"}),True,frozenset({"gpt-test"}))
    guard=AgentInferenceBudgetGuard(ledger=ledger,provider_registry=ProviderRegistry(environ={"OPENAI_API_KEY":"present"}),
        approval=approval,project_id="project-a",run_id="run-a",
        quote_resolver=lambda *args:{"amount_minor":1,"currency":"USD","quote_ref":"quote-a"},
        settlement_resolver=lambda *args:{"actual_minor":1,"settlement_ref":"settle-a"})
    with pytest.raises(BudgetUnavailable):
        guard.reserve(provider="openai",model="gpt-test",messages=[{"role":"user"}],max_output_tokens=10)

def test_agent_budget_guard_requires_exact_provider_and_model_approval(tmp_path):
    guard,_,_=setup_guard(tmp_path)
    with pytest.raises(PermissionError):
        guard.reserve(provider="deepseek",model="deepseek-chat",messages=[{"role":"user"}],max_output_tokens=10)

def test_agent_budget_guard_rejects_untrusted_quote_and_settlement(tmp_path):
    guard,_,_=setup_guard(tmp_path)
    guard.quote_resolver=lambda *args:{"amount_minor":0,"currency":"USD","quote_ref":"bad"}
    with pytest.raises(ValueError):
        guard.reserve(provider="openai",model="gpt-test",messages=[{"role":"user"}],max_output_tokens=10)
