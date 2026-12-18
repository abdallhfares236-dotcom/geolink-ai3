"""Tests for the no-inference provider reachability command."""
import json

import provider_live_check


def test_live_check_reports_only_health_and_skips_missing_credentials(monkeypatch, capsys):
    class FakeHealth:
        def __init__(self, **kwargs):
            pass

        def probe(self, provider):
            from provider_health import ProviderHealth
            if provider == "openai":
                return ProviderHealth(provider, "reachable", 12.5, 1.0, None)
            return ProviderHealth(provider, "unknown", None, None, "not_configured")

    monkeypatch.setattr(provider_live_check, "ProviderHealthService", FakeHealth)
    assert provider_live_check.main(["--providers", "openai,groq"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "health_only_no_inference"
    assert payload["providers"]["openai"]["state"] == "reachable"
    assert payload["providers"]["groq"]["reason"] == "not_configured"
    assert payload["summary"]["reachable"] == 1
    assert payload["summary"]["unconfigured"] == 1


def test_live_check_require_all_fails_when_credentials_are_missing(monkeypatch):
    class FakeHealth:
        def __init__(self, **kwargs):
            pass

        def probe(self, provider):
            from provider_health import ProviderHealth
            return ProviderHealth(provider, "unknown", reason="not_configured")

    monkeypatch.setattr(provider_live_check, "ProviderHealthService", FakeHealth)
    assert provider_live_check.main(["--providers", "openai", "--require-all"]) == 1


def test_live_check_fails_for_configured_but_unreachable_provider(monkeypatch):
    class FakeHealth:
        def __init__(self, **kwargs):
            pass

        def probe(self, provider):
            from provider_health import ProviderHealth
            return ProviderHealth(provider, "degraded", reason="health_check_negative")

    monkeypatch.setattr(provider_live_check, "ProviderHealthService", FakeHealth)
    assert provider_live_check.main(["--providers", "openai"]) == 1

 
def test_openrouter_is_in_live_provider_allowlist():
    assert "openrouter" in provider_live_check.registered_provider_ids()
