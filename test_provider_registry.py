import pytest

from provider_registry import ProviderPolicyError, ProviderRegistry


def test_registry_lists_only_adapters_with_existing_implementations():
    registry = ProviderRegistry(environ={})
    names = {item.provider_id for item in registry.list_capabilities()}
    assert names == {
        "mock", "local", "offline", "ollama",
        "gemini", "openai", "anthropic", "groq", "deepseek", "openrouter", "huggingface",
    }


def test_registry_never_exposes_credential_values():
    secret = "do-not-return-this-secret"
    registry = ProviderRegistry(environ={"OPENAI_API_KEY": secret})
    capability = registry.get("openai")
    assert capability is not None
    assert capability.credential_env == ("OPENAI_API_KEY",)
    assert secret not in repr(capability)
    assert registry.is_configured("openai") is True


def test_local_and_mock_routes_need_no_paid_authorization():
    registry = ProviderRegistry(environ={})
    assert registry.select().provider_id == "mock"
    assert registry.select("ollama").local_only is True
    assert registry.select("local").local_only is True


def test_paid_provider_requires_explicit_authorization_and_allowlist():
    registry = ProviderRegistry(environ={"DEEPSEEK_API_KEY": "configured"})
    try:
        registry.select("deepseek")
    except ProviderPolicyError as exc:
        assert "not authorized" in str(exc)
    else:
        raise AssertionError("paid provider must be denied by default")

    try:
        registry.select("deepseek", allow_paid_calls=True)
    except ProviderPolicyError as exc:
        assert "allowlisted" in str(exc)
    else:
        raise AssertionError("paid provider must require a per-task allowlist")

    selected = registry.select(
        "deepseek",
        allow_paid_calls=True,
        allowed_providers={"deepseek"},
    )
    assert selected.provider_id == "deepseek"


def test_paid_provider_without_credentials_fails_closed():
    registry = ProviderRegistry(environ={})
    try:
        registry.select(
            "openai",
            allow_paid_calls=True,
            allowed_providers={"openai"},
        )
    except ProviderPolicyError as exc:
        assert "credentials" in str(exc)
    else:
        raise AssertionError("missing credentials must be denied")


def test_unknown_or_disallowed_providers_fail_closed():
    registry = ProviderRegistry(environ={})
    for provider in ("unknown-provider", "", None):
        try:
            registry.select(provider)
        except ProviderPolicyError:
            pass
        else:
            raise AssertionError("invalid provider must be denied")

    try:
        registry.select("mock", allowed_providers={"ollama"})
    except ProviderPolicyError as exc:
        assert "not allowlisted" in str(exc)
    else:
        raise AssertionError("disallowed local provider must be denied")


def test_provider_configuration_reports_presence_not_secret_content():
    registry = ProviderRegistry(environ={"GEMINI_API_KEY": "secret"})
    assert registry.is_configured("gemini") is True
    assert registry.is_configured("openai") is False
    assert registry.is_configured("not-registered") is False



def test_openrouter_requires_separate_free_approval_and_explicit_free_model():
    registry = ProviderRegistry(environ={"OPENROUTER_API_KEY": "configured"})
    with pytest.raises(ProviderPolicyError):
        registry.select("openrouter", allowed_providers={"openrouter"},
                        model_name="openai/gpt-oss-20b:free")
    with pytest.raises(ProviderPolicyError):
        registry.select("openrouter", allowed_providers={"openrouter"},
                        allow_free_calls=True, model_name="openai/gpt-oss-20b")
    selected = registry.select(
        "openrouter", allowed_providers={"openrouter"},
        allow_free_calls=True, model_name="openai/gpt-oss-20b:free",
    )
    assert selected.billing_mode == "free_only"
    assert selected.requires_credential is True
    assert selected.requires_budget is False


def test_huggingface_requires_exact_paid_provider_approval_and_token():
    registry = ProviderRegistry(environ={"HF_TOKEN": "configured-test-token"})
    with pytest.raises(ProviderPolicyError):
        registry.select("huggingface")
    selected = registry.select(
        "huggingface", allow_paid_calls=True,
        allowed_providers={"huggingface"},
        model_name="meta-llama/Llama-3.3-70B-Instruct",
    )
    assert selected.provider_id == "huggingface"
    assert selected.requires_budget is True


def test_huggingface_missing_token_fails_closed():
    registry = ProviderRegistry(environ={})
    with pytest.raises(ProviderPolicyError, match="credentials"):
        registry.select(
            "huggingface", allow_paid_calls=True,
            allowed_providers={"huggingface"},
            model_name="meta-llama/Llama-3.3-70B-Instruct",
        )


def test_anthropic_requires_exact_paid_approval_and_credential():
    registry = ProviderRegistry(environ={"ANTHROPIC_API_KEY": "configured-test-key"})
    with pytest.raises(ProviderPolicyError):
        registry.select("anthropic")
    selected = registry.select(
        "anthropic", allow_paid_calls=True, allowed_providers={"anthropic"},
        model_name="claude-sonnet-4-5-20250929",
    )
    assert selected.provider_id == "anthropic"
    assert selected.requires_budget is True


def test_anthropic_missing_credential_fails_closed():
    registry = ProviderRegistry(environ={})
    with pytest.raises(ProviderPolicyError, match="credentials"):
        registry.select(
            "anthropic", allow_paid_calls=True, allowed_providers={"anthropic"},
            model_name="claude-sonnet-4-5-20250929",
        )
