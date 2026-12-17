"""Transactional budget reservation and settlement ledger.

Amounts are integer minor currency units from a trusted quote/settlement source.
This module never estimates prices or calls providers.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import re
import sqlite3
from pathlib import Path
from typing import Any, Mapping

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_SCOPES = {"project", "run"}


class BudgetLedgerError(RuntimeError):
    """Base error for budget ledger operations."""


class BudgetConflict(BudgetLedgerError):
    """Raised when an idempotency or budget invariant would be violated."""


class BudgetUnavailable(BudgetLedgerError):
    """Raised when a required budget or trusted quote is unavailable."""


class BudgetLedger:
    """SQLite ledger for atomic project/run reservations and settlement."""

    def __init__(self, database_path: str = "data/geolink_budgets.sqlite3") -> None:
        self.database_path = str(database_path)
        if self.database_path == ":memory:":
            raise ValueError("BudgetLedger requires a file-backed database")
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS geolink_budget_accounts (
                    scope_type TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    limit_minor INTEGER NOT NULL,
                    reserved_minor INTEGER NOT NULL DEFAULT 0,
                    spent_minor INTEGER NOT NULL DEFAULT 0,
                    policy_ref TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (scope_type, scope_id)
                );
                CREATE TABLE IF NOT EXISTS geolink_budget_reservations (
                    reservation_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL,
                    currency TEXT NOT NULL,
                    quote_ref TEXT NOT NULL,
                    state TEXT NOT NULL,
                    actual_minor INTEGER,
                    settlement_ref TEXT,
                    release_reason TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS geolink_budget_reservation_scopes (
                    reservation_id TEXT NOT NULL REFERENCES geolink_budget_reservations(reservation_id),
                    scope_type TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    PRIMARY KEY (reservation_id, scope_type, scope_id)
                );
                CREATE INDEX IF NOT EXISTS idx_budget_reservation_state
                    ON geolink_budget_reservations(state);
            """)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.database_path, timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _identifier(value: Any, name: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{name} must be a valid identifier")
        return value

    @staticmethod
    def _amount(value: Any, name: str, *, allow_zero: bool = False) -> int:
        minimum = 0 if allow_zero else 1
        if (not isinstance(value, int) or isinstance(value, bool)
                or value < minimum or value > 9_000_000_000_000_000_000):
            raise ValueError(f"{name} must be an integer minor-unit amount between {minimum} and 9e18")
        return value

    @staticmethod
    def _currency(value: Any) -> str:
        if not isinstance(value, str) or not _CURRENCY.fullmatch(value):
            raise ValueError("currency must be an uppercase three-letter code")
        return value

    @classmethod
    def _scopes(cls, scopes: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
        if not isinstance(scopes, Mapping) or not scopes or set(scopes) - _SCOPES:
            raise ValueError("scopes must include project and/or run identifiers")
        normalized = []
        for scope_type, scope_id in scopes.items():
            normalized.append((scope_type, cls._identifier(scope_id, f"{scope_type}_id")))
        return tuple(sorted(normalized))

    def configure_budget(
        self, *, scope_type: str, scope_id: str, limit_minor: int,
        currency: str, policy_ref: str,
    ) -> dict[str, Any]:
        if scope_type not in _SCOPES:
            raise ValueError("scope_type must be project or run")
        self._identifier(scope_id, "scope_id")
        limit_minor = self._amount(limit_minor, "limit_minor", allow_zero=True)
        currency = self._currency(currency)
        self._identifier(policy_ref, "policy_ref")
        now = self._now()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                current = conn.execute(
                    "SELECT * FROM geolink_budget_accounts WHERE scope_type=? AND scope_id=?",
                    (scope_type, scope_id),
                ).fetchone()
                if current is not None:
                    if current["currency"] != currency:
                        raise BudgetConflict("budget currency cannot change after account creation")
                    if limit_minor < current["reserved_minor"] + current["spent_minor"]:
                        raise BudgetConflict("new budget limit is below reserved plus spent usage")
                    conn.execute("""
                        UPDATE geolink_budget_accounts
                        SET limit_minor=?, policy_ref=?, updated_at=?
                        WHERE scope_type=? AND scope_id=?
                    """, (limit_minor, policy_ref, now, scope_type, scope_id))
                else:
                    conn.execute("""
                        INSERT INTO geolink_budget_accounts
                        (scope_type, scope_id, currency, limit_minor, policy_ref, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                    """, (scope_type, scope_id, currency, limit_minor, policy_ref, now))
                row = conn.execute(
                    "SELECT * FROM geolink_budget_accounts WHERE scope_type=? AND scope_id=?",
                    (scope_type, scope_id),
                ).fetchone()
                conn.commit()
                return dict(row)
            except Exception:
                conn.rollback()
                raise

    def reserve(
        self, *, reservation_id: str, task_id: str, scopes: Mapping[str, str],
        amount_minor: int, currency: str, quote_ref: str,
    ) -> dict[str, Any]:
        reservation_id = self._identifier(reservation_id, "reservation_id")
        task_id = self._identifier(task_id, "task_id")
        normalized_scopes = self._scopes(scopes)
        amount_minor = self._amount(amount_minor, "amount_minor")
        currency = self._currency(currency)
        quote_ref = self._identifier(quote_ref, "quote_ref")
        now = self._now()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT * FROM geolink_budget_reservations WHERE reservation_id=?",
                    (reservation_id,),
                ).fetchone()
                if existing is not None:
                    old_scopes = tuple((row["scope_type"], row["scope_id"]) for row in conn.execute(
                        "SELECT scope_type, scope_id FROM geolink_budget_reservation_scopes WHERE reservation_id=? ORDER BY scope_type, scope_id",
                        (reservation_id,),
                    ).fetchall())
                    if (existing["task_id"], existing["amount_minor"], existing["currency"],
                        existing["quote_ref"], old_scopes) != (
                        task_id, amount_minor, currency, quote_ref, normalized_scopes
                    ):
                        raise BudgetConflict("reservation_id was reused with different terms")
                    conn.commit()
                    return dict(existing)
                accounts = []
                for scope_type, scope_id in normalized_scopes:
                    account = conn.execute(
                        "SELECT * FROM geolink_budget_accounts WHERE scope_type=? AND scope_id=?",
                        (scope_type, scope_id),
                    ).fetchone()
                    if account is None:
                        raise BudgetUnavailable(f"no configured {scope_type} budget")
                    if account["currency"] != currency:
                        raise BudgetConflict("reservation currency does not match budget currency")
                    available = account["limit_minor"] - account["spent_minor"] - account["reserved_minor"]
                    if available < amount_minor:
                        raise BudgetUnavailable(f"insufficient remaining {scope_type} budget")
                    accounts.append((scope_type, scope_id))
                conn.execute("""
                    INSERT INTO geolink_budget_reservations
                    (reservation_id, task_id, amount_minor, currency, quote_ref, state, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'reserved', ?, ?)
                """, (reservation_id, task_id, amount_minor, currency, quote_ref, now, now))
                for scope_type, scope_id in accounts:
                    conn.execute("""
                        UPDATE geolink_budget_accounts SET reserved_minor=reserved_minor+?, updated_at=?
                        WHERE scope_type=? AND scope_id=?
                    """, (amount_minor, now, scope_type, scope_id))
                    conn.execute("""
                        INSERT INTO geolink_budget_reservation_scopes
                        (reservation_id, scope_type, scope_id) VALUES (?, ?, ?)
                    """, (reservation_id, scope_type, scope_id))
                row = conn.execute(
                    "SELECT * FROM geolink_budget_reservations WHERE reservation_id=?",
                    (reservation_id,),
                ).fetchone()
                conn.commit()
                return dict(row)
            except Exception:
                conn.rollback()
                raise

    def settle(
        self, reservation_id: str, *, actual_minor: int, settlement_ref: str,
    ) -> dict[str, Any]:
        reservation_id = self._identifier(reservation_id, "reservation_id")
        actual_minor = self._amount(actual_minor, "actual_minor", allow_zero=True)
        settlement_ref = self._identifier(settlement_ref, "settlement_ref")
        now = self._now()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM geolink_budget_reservations WHERE reservation_id=?",
                    (reservation_id,),
                ).fetchone()
                if row is None:
                    raise BudgetUnavailable("reservation was not found")
                if row["state"] in {"settled", "settled_overrun"}:
                    if row["actual_minor"] == actual_minor and row["settlement_ref"] == settlement_ref:
                        conn.commit()
                        return dict(row)
                    raise BudgetConflict("reservation was already settled with different values")
                if row["state"] != "reserved":
                    raise BudgetConflict("only reserved amounts can be settled")
                scopes = conn.execute(
                    "SELECT scope_type, scope_id FROM geolink_budget_reservation_scopes WHERE reservation_id=?",
                    (reservation_id,),
                ).fetchall()
                for scope in scopes:
                    account = conn.execute("""
                        SELECT spent_minor FROM geolink_budget_accounts
                        WHERE scope_type=? AND scope_id=?
                    """, (scope["scope_type"], scope["scope_id"])).fetchone()
                    if account is None or actual_minor > 9_000_000_000_000_000_000 - account["spent_minor"]:
                        raise BudgetConflict("settlement exceeds the ledger's safe integer range")
                    conn.execute("""
                        UPDATE geolink_budget_accounts
                        SET reserved_minor=reserved_minor-?, spent_minor=spent_minor+?, updated_at=?
                        WHERE scope_type=? AND scope_id=?
                    """, (row["amount_minor"], actual_minor, now, scope["scope_type"], scope["scope_id"]))
                state = "settled_overrun" if actual_minor > row["amount_minor"] else "settled"
                conn.execute("""
                    UPDATE geolink_budget_reservations
                    SET state=?, actual_minor=?, settlement_ref=?, updated_at=?
                    WHERE reservation_id=?
                """, (state, actual_minor, settlement_ref, now, reservation_id))
                updated = conn.execute(
                    "SELECT * FROM geolink_budget_reservations WHERE reservation_id=?",
                    (reservation_id,),
                ).fetchone()
                conn.commit()
                return dict(updated)
            except Exception:
                conn.rollback()
                raise

    def release(self, reservation_id: str, *, reason_code: str) -> dict[str, Any]:
        """Release only when caller has established that no billable side effect occurred."""
        reservation_id = self._identifier(reservation_id, "reservation_id")
        reason_code = self._identifier(reason_code, "reason_code")
        now = self._now()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM geolink_budget_reservations WHERE reservation_id=?",
                    (reservation_id,),
                ).fetchone()
                if row is None:
                    raise BudgetUnavailable("reservation was not found")
                if row["state"] == "released" and row["release_reason"] == reason_code:
                    conn.commit()
                    return dict(row)
                if row["state"] != "reserved":
                    raise BudgetConflict("only reserved amounts can be released")
                scopes = conn.execute(
                    "SELECT scope_type, scope_id FROM geolink_budget_reservation_scopes WHERE reservation_id=?",
                    (reservation_id,),
                ).fetchall()
                for scope in scopes:
                    conn.execute("""
                        UPDATE geolink_budget_accounts SET reserved_minor=reserved_minor-?, updated_at=?
                        WHERE scope_type=? AND scope_id=?
                    """, (row["amount_minor"], now, scope["scope_type"], scope["scope_id"]))
                conn.execute("""
                    UPDATE geolink_budget_reservations
                    SET state='released', release_reason=?, updated_at=?
                    WHERE reservation_id=?
                """, (reason_code, now, reservation_id))
                updated = conn.execute(
                    "SELECT * FROM geolink_budget_reservations WHERE reservation_id=?",
                    (reservation_id,),
                ).fetchone()
                conn.commit()
                return dict(updated)
            except Exception:
                conn.rollback()
                raise

    def summary(self, *, scope_type: str, scope_id: str) -> dict[str, Any]:
        if scope_type not in _SCOPES:
            raise ValueError("scope_type must be project or run")
        self._identifier(scope_id, "scope_id")
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM geolink_budget_accounts WHERE scope_type=? AND scope_id=?",
                (scope_type, scope_id),
            ).fetchone()
        if row is None:
            raise BudgetUnavailable(f"no configured {scope_type} budget")
        result = dict(row)
        result["available_minor"] = result["limit_minor"] - result["spent_minor"] - result["reserved_minor"]
        result["over_budget"] = result["spent_minor"] > result["limit_minor"]
        return result
