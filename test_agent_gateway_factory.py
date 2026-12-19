import pytest
from agent_gateway_factory import (
    LOCAL_MODEL_LABEL, OPENROUTER_FREE_PREFIX, available_agent_models,
    create_agent_gateway,
)
from agent_provider_gateway import AgentProviderError

def test_local_is_default_and_paid_providers_are_never_offered():
    options=available_agent_models({})
    assert options==[LOCAL_MODEL_LABEL]
    assert not any("OpenAI" in x or "Anthropic" in x for x in options)

def test_openrouter_free_model_requires_server_allowlist_and_credential():
    env={"GEOLINK_ALLOW_FREE_CALLS":"true","GEOLINK_ALLOWED_PROVIDERS":"openrouter",
         "GEOLINK_OPENROUTER_FREE_MODEL":"vendor/model:free","OPENROUTER_API_KEY":"configured"}
    options=available_agent_models(env)
    assert options==[LOCAL_MODEL_LABEL,OPENROUTER_FREE_PREFIX+"vendor/model:free"]
    gateway=create_agent_gateway(options[1],environ=env)
    assert gateway.provider=="openrouter"
    assert gateway.model_name=="vendor/model:free"

def test_free_model_not_offered_without_explicit_task_policy():
    env={"GEOLINK_OPENROUTER_FREE_MODEL":"vendor/model:free","OPENROUTER_API_KEY":"configured"}
    assert available_agent_models(env)==[LOCAL_MODEL_LABEL]
    with pytest.raises(AgentProviderError):
        create_agent_gateway(OPENROUTER_FREE_PREFIX+"vendor/model:free",environ=env)

def test_openrouter_model_identifier_must_be_explicitly_free():
    env={"GEOLINK_ALLOW_FREE_CALLS":"true","GEOLINK_ALLOWED_PROVIDERS":"openrouter",
         "GEOLINK_OPENROUTER_FREE_MODEL":"vendor/model","OPENROUTER_API_KEY":"configured"}
    assert available_agent_models(env)==[LOCAL_MODEL_LABEL]
