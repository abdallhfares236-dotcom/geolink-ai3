from provider_registry import ProviderPolicyError, ProviderRegistry


def test_registry_lists_only_adapters_with_existing_implementations():
    registry = ProviderRegistry(environ={})
    names = {item.provider_id for item in registry.list_capabilities()}
    assert names == {
        "mock", "local", "offline", "ollama",
        "gemini", "openai", "groq", "deepseek", "anthropic", "huggingface", "openrouter",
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

 
def test_openrouter_is_registered_but_remains_approval_gated():
    registry = ProviderRegistry(environ={"OPENROUTER_API_KEY": "configured"})
    assert registry.is_configured("openrouter") is True
    try:
        registry.select("openrouter")
    except ProviderPolicyError as exc:
        assert "not authorized" in str(exc)
    else:
        raise AssertionError("OpenRouter must not bypass task approval gates")


def test_openrouter_free_route_requires_separate_trusted_free_approval():
    registry = ProviderRegistry(environ={"OPENROUTER_API_KEY": "configured"})
    model = "openai/gpt-oss-20b:free"
    for kwargs in (
        {"allow_paid_calls": True, "allowed_providers": {"openrouter"}},
        {"allow_free_calls": False, "allowed_providers": {"openrouter"}},
        {"allow_free_calls": True, "allowed_providers": {"openai"}},
        {"allow_free_calls": True, "allowed_providers": {"openrouter"}},
    ):
        try:
            registry.select("openrouter", model_name=model, **kwargs)
        except ProviderPolicyError:
            pass
        else:
            raise AssertionError("free route must require explicit free approval")

    selected = registry.select(
        "openrouter", model_name=model, allow_free_calls=True,
        allowed_providers={"openrouter"},
    )
    assert selected.billing_mode == "free_only"
    assert selected.requires_budget is False


def test_openrouter_rejects_paid_or_implicit_model_ids_even_with_paid_approval():
    registry = ProviderRegistry(environ={"OPENROUTER_API_KEY": "configured"})
    for model in (None, "", "openai/gpt-4o", "explicit-model:free"):
        try:
            registry.select(
                "openrouter", model_name=model, allow_free_calls=True,
                allow_paid_calls=True, allowed_providers={"openrouter"},
            )
        except ProviderPolicyError:
            pass
        else:
            raise AssertionError("OpenRouter must reject paid or implicit model ids")


def test_openrouter_free_route_requires_configured_credential():
    registry = ProviderRegistry(environ={})
    try:
        registry.select(
            "openrouter", model_name="openai/gpt-oss-20b:free",
            allow_free_calls=True, allowed_providers={"openrouter"},
        )
    except ProviderPolicyError as exc:
        assert "credentials" in str(exc)
    else:
        raise AssertionError("missing OpenRouter key must be denied")



def test_provider_capability_rejects_unknown_billing_modes():
    import pytest
    from provider_registry import ProviderCapability
    with pytest.raises(ValueError, match="billing_mode"):
        ProviderCapability("example", "model", "https", ("EXAMPLE_KEY",), billing_mode="unknown")
    with pytest.raises(ValueError, match="credential"):
        ProviderCapability("example", "model", "https", billing_mode="paid")



def test_openrouter_rejects_malformed_model_ids_at_registry_boundary():
    registry = ProviderRegistry(environ={"OPENROUTER_API_KEY": "configured"})
    for model in ("model with spaces:free", "model/with\\nnewline:free", "../unsafe:free", "x" * 129 + ":free"):
        try:
            registry.select("openrouter", model_name=model, allow_free_calls=True, allowed_providers={"openrouter"})
        except ProviderPolicyError:
            pass
        else:
            raise AssertionError("malformed model ID must be rejected before gateway access")
