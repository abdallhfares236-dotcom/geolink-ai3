"""Authenticated facade for durable approvals.

ApprovalStore is a persistence primitive and trusts its caller. Applications must
expose decisions only through this service with a trusted principal provider.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Callable

from approval_store import ApprovalStore


_STORE_METHODS = (
    "create_request",
    "decide",
    "consume",
    "list_requests",
)


def _validate_store_backend(store: Any) -> None:
    """Accept the shared SQLite/PostgreSQL persistence contract, not one concrete class."""
    missing = [name for name in _STORE_METHODS if not callable(getattr(store, name, None))]
    if missing:
        raise TypeError(
            "store must implement the approval backend contract; missing: "
            + ", ".join(missing)
        )


class AuthenticatedApprovalService:
    """Resolve approver identity from a trusted deployment callback, never UI input."""

    def __init__(
        self,
        store: Any,
        principal_provider: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        _validate_store_backend(store)
        if principal_provider is not None and not callable(principal_provider):
            raise TypeError("principal_provider must be callable")
        self.store = store
        self.principal_provider = principal_provider

    @property
    def is_configured(self) -> bool:
        return callable(self.principal_provider)

    def list_requests(
        self, *, status: str | None = None, limit: int = 50,
    ) -> list[dict[str, Any]]:
        return self.store.list_requests(status=status, limit=limit)

    def request(self, **kwargs: Any) -> dict[str, Any]:
        return self.store.create_request(**kwargs)

    def decide(
        self, request_id: str, *, decision: str, reason: str = "",
    ) -> dict[str, Any]:
        if not callable(self.principal_provider):
            return {"ok": False, "status": "identity_provider_unavailable"}
        try:
            principal = self.principal_provider()
        except Exception:
            return {"ok": False, "status": "identity_provider_error"}
        if not isinstance(principal, Mapping):
            return {"ok": False, "status": "unauthenticated"}
        if principal.get("authenticated") is not True:
            return {"ok": False, "status": "unauthenticated"}
        subject = principal.get("subject")
        role = principal.get("role")
        if not isinstance(subject, str) or not subject.strip():
            return {"ok": False, "status": "unauthenticated"}
        if role != "admin":
            return {"ok": False, "status": "denied"}
        return self.store.decide(
            request_id,
            decision=decision,
            decided_by=subject,
            decided_role=role,
            reason=reason,
        )

    def consume(self, request_id: str, **kwargs: Any) -> dict[str, Any]:
        return self.store.consume(request_id, **kwargs)
