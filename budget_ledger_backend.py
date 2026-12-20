"""Structural contract shared by SQLite and PostgreSQL budget ledgers."""
from __future__ import annotations

from typing import Any, Mapping, Protocol


class BudgetLedgerBackend(Protocol):
    """Transactional budget API consumed by governed model execution."""

    def configure_budget(
        self, *, scope_type: str, scope_id: str, limit_minor: int,
        currency: str, policy_ref: str,
    ) -> dict[str, Any]: ...

    def reserve(
        self, *, reservation_id: str, task_id: str, scopes: Mapping[str, str],
        amount_minor: int, currency: str, quote_ref: str,
    ) -> dict[str, Any]: ...

    def settle(
        self, reservation_id: str, *, actual_minor: int, settlement_ref: str,
    ) -> dict[str, Any]: ...

    def release(
        self, reservation_id: str, *, reason_code: str,
    ) -> dict[str, Any]: ...

    def summary(self, *, scope_type: str, scope_id: str) -> dict[str, Any]: ...
