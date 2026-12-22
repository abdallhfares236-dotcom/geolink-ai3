"""Trusted, deployment-injected provider approval; never sourced from task payloads."""
from __future__ import annotations
from dataclasses import dataclass
import re

_MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")
_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_PROVIDER = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")

@dataclass(frozen=True)
class TrustedProviderApproval:
    """Immutable approval supplied by trusted application configuration."""
    approval_id: str
    task_id: str
    approved_by: str
    allowed_providers: frozenset[str]
    allow_paid_calls: bool = False
    allowed_models: frozenset[str] = frozenset()
    allow_free_calls: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.approval_id, str) or not _ID.fullmatch(self.approval_id):
            raise ValueError("approval_id must be a valid identifier")
        if not isinstance(self.task_id, str) or not _TASK_ID.fullmatch(self.task_id):
            raise ValueError("task_id must be a valid identifier")
        if not isinstance(self.approved_by, str) or not _ID.fullmatch(self.approved_by):
            raise ValueError("approved_by must be a valid identifier")
        if not isinstance(self.allowed_providers, (set, frozenset, tuple, list)):
            raise ValueError("allowed_providers must be a collection of provider ids")
        providers = frozenset(self.allowed_providers)
        if any(not isinstance(item, str) or not _PROVIDER.fullmatch(item) for item in providers):
            raise ValueError("allowed_providers contains an invalid provider id")
        if not isinstance(self.allow_paid_calls, bool):
            raise ValueError("allow_paid_calls must be boolean")
        object.__setattr__(self, "allowed_providers", providers)
        if self.allow_paid_calls and not providers:
            raise ValueError("paid approval requires an explicit provider allowlist")
        if not isinstance(self.allowed_models, (set, frozenset, tuple, list)):
            raise ValueError("allowed_models must be a collection of model identifiers")
        models = frozenset(self.allowed_models)
        if any(not isinstance(item, str) or not _MODEL_NAME.fullmatch(item) for item in models):
            raise ValueError("allowed_models contains an invalid model identifier")
        object.__setattr__(self, "allowed_models", models)
        if not isinstance(self.allow_free_calls, bool):
            raise ValueError("allow_free_calls must be boolean")
        if self.allow_free_calls and not providers:
            raise ValueError("free approval requires an explicit provider allowlist")
