import json
from datetime import datetime,timezone,timedelta
import pytest
from agent_gateway_factory import LOCAL_MODEL_LABEL,PAID_MODEL_PREFIX,OPENROUTER_FREE_PREFIX,available_agent_models,create_agent_gateway
from agent_provider_gateway import AgentProviderError
from agent_protocol import AgentMessage

def paid_setup(tmp_path):
    now=datetime.now(timezone.utc)
    payload={"schema_version":1,"prices":[{
        "price_id":"openai-test-v1","provider":"openai","model":"gpt-test","currency":"USD",
        "input_minor_per_million":1000,"output_minor_per_million":2000,
        "source_url":"https://openai.com/api/pricing/","verified_at":(now-timedelta(days=1)).isoformat(),
        "expires_at":(now+timedelta(days=30)).isoformat(),"verified_by":"admin-1"}]}
    pricing=tmp_path/"pricing.json";pricing.write_text(json.dumps(payload),encoding="utf-8")
    approval={"approval_id":"approval-1","task_id":"run-1","approved_by":"admin-1",
        "allowed_providers":["openai"],"allowed_models":["gpt-test"]}
    env={"GEOLINK_ALLOW_PAID_CALLS":"true","GEOLINK_ALLOWED_PROVIDERS":"openai",
        "GEOLINK_PROVIDER_APPROVAL_JSON":json.dumps(approval),"GEOLINK_PROJECT_BUDGET_MINOR":"10000",
        "GEOLINK_RUN_BUDGET_MINOR":"5000","GEOLINK_BUDGET_POLICY_REF":"policy-v1",
        "GEOLINK_BUDGET_CURRENCY":"USD","GEOLINK_MODEL_PRICING_PATH":str(pricing),
        "GEOLINK_BUDGET_LEDGER_BACKEND":"sqlite","GEOLINK_BUDGET_DB_PATH":str(tmp_path/"budget.sqlite3"),
        "OPENAI_API_KEY":"test-secret"}
    return env

def test_paid_model_is_not_offered_without_budget_or_approval():
    assert available_agent_models({})==[LOCAL_MODEL_LABEL]
    env={"GEOLINK_ALLOW_PAID_CALLS":"true","GEOLINK_ALLOWED_PROVIDERS":"openai",
         "OPENAI_API_KEY":"configured","GEOLINK_PROJECT_BUDGET_MINOR":"1000"}
    assert available_agent_models(env,project_id="project-1",run_id="run-1")==[LOCAL_MODEL_LABEL]

def test_paid_model_requires_run_bound_approval_price_and_project_run_budgets(tmp_path):
    env=paid_setup(tmp_path);selected=PAID_MODEL_PREFIX+"openai/gpt-test"
    assert available_agent_models(env,project_id="project-1",run_id="run-1")==[LOCAL_MODEL_LABEL,selected]
    gateway=create_agent_gateway(selected,environ=env,project_id="project-1",run_id="run-1")
    reservation=gateway.budget_guard.reserve(provider="openai",model="gpt-test",
        messages=[AgentMessage(role="user",content="hello")],max_output_tokens=100)
    assert reservation["ledger_state"]=="reserved"
    settled=gateway.budget_guard.settle(reservation,usage={"input_tokens":10,"output_tokens":5},
        provider="openai",model="gpt-test")
    assert settled["state"]=="settled"

def test_paid_model_is_not_offered_for_another_run_or_expired_price(tmp_path):
    env=paid_setup(tmp_path)
    assert available_agent_models(env,project_id="project-1",run_id="other-run")==[LOCAL_MODEL_LABEL]
    path=env["GEOLINK_MODEL_PRICING_PATH"]
    payload=json.loads(open(path,encoding="utf-8").read())
    payload["prices"][0]["expires_at"]=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
    open(path,"w",encoding="utf-8").write(json.dumps(payload))
    assert available_agent_models(env,project_id="project-1",run_id="run-1")==[LOCAL_MODEL_LABEL]

def test_paid_selection_cannot_bypass_exact_allowlists(tmp_path):
    env=paid_setup(tmp_path)
    with pytest.raises(AgentProviderError):
        create_agent_gateway(PAID_MODEL_PREFIX+"deepseek/deepseek-chat",environ=env,project_id="project-1",run_id="run-1")
    with pytest.raises(AgentProviderError):
        create_agent_gateway(PAID_MODEL_PREFIX+"openai/gpt-test",environ=env,project_id="project-1",run_id="other-run")

def test_free_provider_remains_separately_fail_closed():
    env={"GEOLINK_ALLOW_FREE_CALLS":"true","GEOLINK_ALLOWED_PROVIDERS":"openrouter",
         "GEOLINK_OPENROUTER_FREE_MODEL":"vendor/model:free","OPENROUTER_API_KEY":"test-token"}
    assert available_agent_models(env)==[LOCAL_MODEL_LABEL,OPENROUTER_FREE_PREFIX+"vendor/model:free"]
