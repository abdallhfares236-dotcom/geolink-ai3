"""Bounded, credential-safe live health probes for registered model providers."""
from __future__ import annotations

import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Mapping, Any

from model_gateway import ModelGateway
from provider_registry import ProviderRegistry
from provider_health import ProviderHealthRegistry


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
        if provider not in ModelGateway.PROVIDER_DEFAULTS:
            return self.health.set_configured(provider, False)
        capability = self.registry.get(provider)
        key = self._key(provider)
        if capability is None or (capability.requires_credential and not key):
            return self.health.set_configured(provider, False)

        base = ModelGateway.PROVIDER_DEFAULTS[provider][1]
        if provider == "gemini":
            url = base + "/v1beta/models?pageSize=1"
            headers = {"x-goog-api-key": key}
        else:
            url = base + "/v1/models"
            headers = {"Authorization": "Bearer " + key}
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname != urllib.parse.urlsplit(base).hostname:
            return self.health.probe(provider, lambda: False, timeout_seconds=self.timeout_seconds)

        def check() -> bool:
            request = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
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
                for provider in sorted(ModelGateway.PROVIDER_DEFAULTS)}
