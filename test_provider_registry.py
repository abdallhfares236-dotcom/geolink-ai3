import pytest

from provider_registry import ProviderPolicyError, ProviderRegistry


def test_registry_lists_only_adapters_with_existing_implementations():
    registry = ProviderRegistry(environ={})
    names = {item.provider_id for item in registry.list_capabilities()}
    assert names == {
        "mock", "local", "offline", "ollama",
        "gemini", "openai", "groq", "deepseek", "openrouter",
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


def test_gemini_hydrogen_is_free_only_under_explicit_task_approval(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    registry = ProviderRegistry()
    with pytest.raises(ProviderPolicyError, match="free provider calls are not authorized"):
        registry.select("gemini", model_name="gemini-4-hydrogen")
    with pytest.raises(ProviderPolicyError, match="explicitly allowlisted"):
        registry.select(
            "gemini", allow_free_calls=True,
            allowed_providers={"openrouter"}, model_name="gemini-4-hydrogen",
        )

    selected = registry.select(
        "gemini", allow_free_calls=True,
        allowed_providers={"gemini"}, model_name="gemini-4-hydrogen",
    )
    assert selected.billing_mode == "free_only"
    assert selected.requires_budget is False
    assert selected.requires_credential is True


def test_gemini_paid_model_cannot_use_free_only_approval(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    registry = ProviderRegistry()
    with pytest.raises(ProviderPolicyError, match="paid provider calls are not authorized"):
        registry.select(
            "gemini", allow_free_calls=True,
            allowed_providers={"gemini"}, model_name="gemini-4-carbon",
        )
