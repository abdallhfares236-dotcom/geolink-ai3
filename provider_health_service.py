"""Bounded, credential-safe live health probes for registered model providers."""
from __future__ import annotations

import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Mapping, Any

from model_gateway import ModelGateway
from provider_registry import ProviderRegistry
from provider_health import ProviderHealthRegistry, RouteCandidate, choose_route


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward provider credentials to a redirect target."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ProviderHealthService:
    """Connect provider configuration, actual HTTPS reachability and route health."""

    def __init__(self, registry: ProviderRegistry | None = None,
                 health: ProviderHealthRegistry | None = None,
                 *, environ: Mapping[str, str] | None = None,
                 timeout_seconds: float = 3.0):
        if not 0.2 <= float(timeout_seconds) <= 10:
            raise ValueError("timeout_seconds must be between 0.2 and 10")
        self.environ = os.environ if environ is None else environ
        self.registry = registry or ProviderRegistry(environ=self.environ)
        self.health = health or ProviderHealthRegistry()
        self.timeout_seconds = float(timeout_seconds)
        self._opener = urllib.request.build_opener(_NoRedirect())

    def _key(self, provider: str) -> str:
        capability = self.registry.get(provider)
        if capability is None:
            return ""
        for name in capability.credential_env:
            value = str(self.environ.get(name, "")).strip()
            if value:
                return value
        return ""

    def probe(self, provider: str):
        defaults = {**ModelGateway.PROVIDER_DEFAULTS, "ollama": ("llama3.2", "http://127.0.0.1:11434")}
        if provider not in defaults:
            return self.health.set_configured(provider, False)
        capability = self.registry.get(provider)
        key = self._key(provider)
        if capability is None or (capability.requires_credential and not key):
            return self.health.set_configured(provider, False)

        base = defaults[provider][1]
        if provider == "ollama":
            supplied = str(self.environ.get("OLLAMA_BASE_URL", base)).rstrip("/")
            parsed_local = urllib.parse.urlsplit(supplied)
            if parsed_local.scheme != "http" or parsed_local.hostname not in {"localhost", "127.0.0.1", "::1"}:
                return self.health.set_configured(provider, False)
            base = supplied
            url = base + "/api/tags"
            headers = {}
        elif provider == "gemini":
            url = base + "/v1beta/models?pageSize=1"
            headers = {"x-goog-api-key": key}
        elif provider == "anthropic":
            url = base + "/v1/models"
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        else:
            url = base + "/v1/models"
            headers = {"Authorization": "Bearer " + key}
        parsed = urllib.parse.urlsplit(url)
        is_loopback_http = parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if (parsed.scheme != "https" and not is_loopback_http) or parsed.hostname != urllib.parse.urlsplit(base).hostname:
            return self.health.probe(provider, lambda: False, timeout_seconds=self.timeout_seconds)

        def check() -> bool:
            request = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with self._opener.open(request, timeout=self.timeout_seconds) as response:
                    if response.status != 200:
                        return False
                    # Do not retain or log provider payloads; cap bytes to bound work.
                    response.read(4096)
                    return True
            except urllib.error.HTTPError:
                return False
            except (urllib.error.URLError, TimeoutError, OSError):
                return False

        self.health.set_configured(provider, True)
        return self.health.probe(provider, check, timeout_seconds=self.timeout_seconds)

    def probe_all(self) -> dict[str, Any]:
        return {provider: self.probe(provider).__dict__
                for provider in sorted({**ModelGateway.PROVIDER_DEFAULTS, "ollama": ("llama3.2", "http://127.0.0.1:11434")})}

    def choose_route(self, metrics_by_provider: dict[str, dict[str, float]], *,
                     allowed_providers: set[str], required_capabilities: set[str],
                     capabilities_by_provider: dict[str, set[str]], budget_available: bool) -> RouteCandidate:
        candidates = []
        for provider, metrics in metrics_by_provider.items():
            health = self.health.get(provider)
            candidates.append(RouteCandidate(
                provider, metrics["quality"], metrics["reliability"],
                metrics["capability_fit"], metrics["latency_efficiency"],
                metrics["economic_efficiency"], health,
            ))
        return choose_route(
            candidates, allowed_providers=allowed_providers,
            required_capabilities=required_capabilities,
            capabilities_by_provider=capabilities_by_provider,
            budget_available=budget_available,
        )
