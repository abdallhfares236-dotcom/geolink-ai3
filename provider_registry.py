"""Static provider capability registry and fail-closed task routing policy.

This module performs no network calls and never reads or returns credential values.
Availability means only that a required credential is configured, not that a
provider endpoint is healthy or reachable.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import os
import re
from typing import Iterable


_PROVIDER_ID = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
# Model IDs are pinned to the provider's published free tier; update only after
# rechecking the official pricing and data-use terms.
FREE_MODEL_ALLOWLIST = {
    "gemini": frozenset({"gemini-4-hydrogen"}),
}


@dataclass(frozen=True)
class ProviderCapability:
    provider_id: str
    default_model: str
    transport: str
    credential_env: tuple[str, ...] = ()
    local_only: bool = False
    text_generation: bool = True
    billing_mode: str = "none"

    def __post_init__(self) -> None:
        if self.billing_mode not in {"none", "paid", "free_only"}:
            raise ValueError("billing_mode must be none, paid, or free_only")
        if self.billing_mode != "none" and not self.credential_env:
            raise ValueError("credentialed billing modes require a credential environment variable")
        if self.billing_mode == "none" and self.credential_env:
            raise ValueError("credentialed providers must declare paid or free_only billing mode")

    @property
    def requires_budget(self) -> bool:
        return self.billing_mode == "paid"

    @property
    def requires_credential(self) -> bool:
        return bool(self.credential_env)


class ProviderPolicyError(ValueError):
    """Raised when a task's provider request violates its routing policy."""


class ProviderRegistry:
    """Read-only metadata for adapters already implemented by GeoLink."""

    _CAPABILITIES = (
        ProviderCapability("mock", "mock-model", "in-process"),
        ProviderCapability("local", "local-model", "in-process", local_only=True),
        ProviderCapability("offline", "offline-model", "in-process", local_only=True),
        ProviderCapability("ollama", "llama3.2", "loopback-http", local_only=True),
        ProviderCapability("gemini", "gemini-4-hydrogen", "https", ("GEMINI_API_KEY", "GOOGLE_API_KEY"), billing_mode="paid"),
        ProviderCapability("openai", "gpt-4o-mini", "https", ("OPENAI_API_KEY",), billing_mode="paid"),
        ProviderCapability("groq", "llama-3.3-70b-versatile", "https", ("GROQ_API_KEY",), billing_mode="paid"),
        ProviderCapability("deepseek", "deepseek-chat", "https", ("DEEPSEEK_API_KEY",), billing_mode="paid"),
        ProviderCapability("openrouter", "explicit-model:free", "https", ("OPENROUTER_API_KEY",), billing_mode="free_only"),
    )

    def __init__(self, environ=None) -> None:
        self._environ = os.environ if environ is None else environ
        self._items = {item.provider_id: item for item in self._CAPABILITIES}

    def get(self, provider_id: str) -> ProviderCapability | None:
        if not isinstance(provider_id, str):
            return None
        return self._items.get(provider_id.strip().lower())

    def list_capabilities(self) -> tuple[ProviderCapability, ...]:
        return tuple(self._items[key] for key in sorted(self._items))

    def is_configured(self, provider_id: str) -> bool:
        capability = self.get(provider_id)
        if capability is None:
            return False
        if not capability.requires_credential:
            return True
        return any(str(self._environ.get(name, "")).strip() for name in capability.credential_env)

    def select(
        self,
        preferred_provider: str | None = "mock",
        *,
        allowed_providers: Iterable[str] | None = None,
        allow_paid_calls: bool = False,
        allow_free_calls: bool = False,
        model_name: str | None = None,
    ) -> ProviderCapability:
        """Resolve one explicit task choice; default safely to mock.

        Paid providers require both an explicit allow_paid_calls=True and an
        explicit allowlist containing that provider. No silent paid fallback
        or credential-dependent provider switching is performed.
        """
        if not isinstance(allow_paid_calls, bool) or not isinstance(allow_free_calls, bool):
            raise ProviderPolicyError("provider approvals must be boolean")
        if not isinstance(preferred_provider, str) or not preferred_provider.strip():
            raise ProviderPolicyError("preferred provider must be a non-empty string")
        selected = preferred_provider.strip().lower()
        if model_name is not None and (
            not isinstance(model_name, str) or not _MODEL_NAME.fullmatch(model_name)
        ):
            raise ProviderPolicyError("model identifier is invalid")
        capability = self.get(selected)
        if capability is None:
            raise ProviderPolicyError("provider is not registered")

        allowed: set[str] | None = None
        if allowed_providers is not None:
            if isinstance(allowed_providers, (str, bytes)):
                raise ProviderPolicyError("allowed_providers must be an iterable of provider ids")
            try:
                allowed = {str(item).strip().lower() for item in allowed_providers}
            except TypeError as exc:
                raise ProviderPolicyError("allowed_providers must be iterable") from exc
            if any(not _PROVIDER_ID.fullmatch(item) for item in allowed):
                raise ProviderPolicyError("allowed_providers contains an invalid provider id")

        billing_mode = capability.billing_mode
        if model_name in FREE_MODEL_ALLOWLIST.get(selected, frozenset()):
            billing_mode = "free_only"
        effective_capability = (
            capability if capability.billing_mode == billing_mode
            else replace(capability, billing_mode=billing_mode)
        )

        if billing_mode == "free_only":
            if not allow_free_calls:
                raise ProviderPolicyError("free provider calls are not authorized")
            if allowed is None or selected not in allowed:
                raise ProviderPolicyError("free provider must be explicitly allowlisted for this task")
            if selected == "openrouter":
                if (not isinstance(model_name, str) or not _MODEL_NAME.fullmatch(model_name)
                        or not model_name.endswith(":free") or model_name == "explicit-model:free"):
                    raise ProviderPolicyError("free OpenRouter provider requires an explicit :free model id")
            elif selected in FREE_MODEL_ALLOWLIST:
                if model_name not in FREE_MODEL_ALLOWLIST[selected]:
                    raise ProviderPolicyError("free Gemini provider model is not in the pinned free-only allowlist")
            else:
                raise ProviderPolicyError("free provider has no pinned model allowlist")
            if not self.is_configured(selected):
                raise ProviderPolicyError("provider credentials are not configured")
        elif effective_capability.requires_credential:
            if not allow_paid_calls:
                raise ProviderPolicyError("paid provider calls are not authorized")
            if allowed is None or selected not in allowed:
                raise ProviderPolicyError("paid provider must be explicitly allowlisted for this task")
            if not self.is_configured(selected):
                raise ProviderPolicyError("provider credentials are not configured")
        elif allowed is not None and selected not in allowed:
            raise ProviderPolicyError("provider is not allowlisted for this task")

        return effective_capability
