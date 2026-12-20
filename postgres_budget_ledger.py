"""Shared PostgreSQL budget ledger for multi-host worker fleets.

All amounts are integer minor currency units from trusted quote/settlement resolvers.
Reservation and settlement updates lock all affected accounts in stable order.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any, Mapping

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from budget_ledger import BudgetConflict, BudgetUnavailable

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_SCOPES = {"project", "run"}
_MAX_AMOUNT = 9_000_000_000_000_000_000


class PostgreSQLBudgetLedger:
    """Transactional shared ledger; safe to use from independent worker hosts."""

    def __init__(self, database_url: str, *, engine: Engine | None = None) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
            raise ValueError("PostgreSQLBudgetLedger requires a PostgreSQL URL")
        normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace("postgresql://", "postgresql+psycopg://", 1)
        self.engine = engine or create_engine(normalized, pool_pre_ping=True, future=True)
        self._initialize()

    def _initialize(self) -> None:
        statements = [
            """CREATE TABLE IF NOT EXISTS geolink_budget_accounts (
                scope_type VARCHAR(16) NOT NULL, scope_id VARCHAR(120) NOT NULL,
                currency VARCHAR(3) NOT NULL, limit_minor BIGINT NOT NULL,
                reserved_minor BIGINT NOT NULL DEFAULT 0, spent_minor BIGINT NOT NULL DEFAULT 0,
                policy_ref VARCHAR(120) NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY(scope_type, scope_id),
                CHECK(scope_type IN ('project','run')),
                CHECK(limit_minor >= 0 AND reserved_minor >= 0 AND spent_minor >= 0))""",
            """CREATE TABLE IF NOT EXISTS geolink_budget_reservations (
                reservation_id VARCHAR(120) PRIMARY KEY, task_id VARCHAR(120) NOT NULL,
                amount_minor BIGINT NOT NULL, currency VARCHAR(3) NOT NULL,
                quote_ref VARCHAR(120) NOT NULL, state VARCHAR(24) NOT NULL,
                actual_minor BIGINT, settlement_ref VARCHAR(120), release_reason VARCHAR(120),
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                CHECK(amount_minor > 0),
                CHECK(state IN ('reserved','settled','settled_overrun','released')),
                CHECK(actual_minor IS NULL OR actual_minor >= 0))""",
            """CREATE TABLE IF NOT EXISTS geolink_budget_reservation_scopes (
                reservation_id VARCHAR(120) NOT NULL REFERENCES geolink_budget_reservations(reservation_id),
                scope_type VARCHAR(16) NOT NULL, scope_id VARCHAR(120) NOT NULL,
                PRIMARY KEY(reservation_id, scope_type, scope_id),
                CHECK(scope_type IN ('project','run')))""",
            "CREATE INDEX IF NOT EXISTS idx_budget_reservation_state ON geolink_budget_reservations(state)",
        ]
        with self.engine.begin() as conn:
            for statement in statements:
                conn.execute(text(statement))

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
                or value < minimum or value > _MAX_AMOUNT):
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
        return tuple(sorted(
            (scope_type, cls._identifier(scope_id, f"{scope_type}_id"))
            for scope_type, scope_id in scopes.items()
        ))

    @staticmethod
    def _dict(row: Any) -> dict[str, Any]:
        return dict(row)

    def configure_budget(self, *, scope_type: str, scope_id: str, limit_minor: int,
                         currency: str, policy_ref: str) -> dict[str, Any]:
        if scope_type not in _SCOPES:
            raise ValueError("scope_type must be project or run")
        self._identifier(scope_id, "scope_id")
        limit_minor = self._amount(limit_minor, "limit_minor", allow_zero=True)
        currency = self._currency(currency)
        self._identifier(policy_ref, "policy_ref")
        now = self._now()
        with self.engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO geolink_budget_accounts
                (scope_type,scope_id,currency,limit_minor,policy_ref,updated_at)
                VALUES (:type,:id,:currency,:limit,:policy,:now)
                ON CONFLICT(scope_type,scope_id) DO NOTHING
            """), {"type": scope_type, "id": scope_id, "currency": currency,
                   "limit": limit_minor, "policy": policy_ref, "now": now})
            row = conn.execute(text("""
                SELECT * FROM geolink_budget_accounts
                WHERE scope_type=:type AND scope_id=:id FOR UPDATE
            """), {"type": scope_type, "id": scope_id}).mappings().one()
            if row["currency"] != currency:
                raise BudgetConflict("budget currency cannot change after account creation")
            if limit_minor < row["reserved_minor"] + row["spent_minor"]:
                raise BudgetConflict("new budget limit is below reserved plus spent usage")
            conn.execute(text("""
                UPDATE geolink_budget_accounts SET limit_minor=:limit,policy_ref=:policy,updated_at=:now
                WHERE scope_type=:type AND scope_id=:id
            """), {"limit": limit_minor, "policy": policy_ref, "now": now,
                   "type": scope_type, "id": scope_id})
            updated = conn.execute(text("""
                SELECT * FROM geolink_budget_accounts
                WHERE scope_type=:type AND scope_id=:id
            """), {"type": scope_type, "id": scope_id}).mappings().one()
            return self._dict(updated)

    def reserve(self, *, reservation_id: str, task_id: str, scopes: Mapping[str, str],
                amount_minor: int, currency: str, quote_ref: str) -> dict[str, Any]:
        reservation_id = self._identifier(reservation_id, "reservation_id")
        task_id = self._identifier(task_id, "task_id")
        normalized_scopes = self._scopes(scopes)
        amount_minor = self._amount(amount_minor, "amount_minor")
        currency = self._currency(currency)
        quote_ref = self._identifier(quote_ref, "quote_ref")
        now = self._now()
        with self.engine.begin() as conn:
            # Serialize duplicate reservation attempts even when the budget is nearly exhausted.
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:id, 0))"),
                         {"id": reservation_id})
            existing = conn.execute(text("""
                SELECT * FROM geolink_budget_reservations
                WHERE reservation_id=:id FOR UPDATE
            """), {"id": reservation_id}).mappings().first()
            if existing is not None:
                old_scopes = tuple(tuple(row) for row in conn.execute(text("""
                    SELECT scope_type,scope_id FROM geolink_budget_reservation_scopes
                    WHERE reservation_id=:id ORDER BY scope_type,scope_id
                """), {"id": reservation_id}).all())
                if (existing["task_id"], existing["amount_minor"], existing["currency"],
                    existing["quote_ref"], old_scopes) != (
                    task_id, amount_minor, currency, quote_ref, normalized_scopes
                ):
                    raise BudgetConflict("reservation_id was reused with different terms")
                return self._dict(existing)

            accounts = []
            for scope_type, scope_id in normalized_scopes:
                account = conn.execute(text("""
                    SELECT * FROM geolink_budget_accounts
                    WHERE scope_type=:type AND scope_id=:id FOR UPDATE
                """), {"type": scope_type, "id": scope_id}).mappings().first()
                if account is None:
                    raise BudgetUnavailable(f"no configured {scope_type} budget")
                if account["currency"] != currency:
                    raise BudgetConflict("reservation currency does not match budget currency")
                available = account["limit_minor"] - account["spent_minor"] - account["reserved_minor"]
                if available < amount_minor:
                    raise BudgetUnavailable(f"insufficient remaining {scope_type} budget")
                accounts.append((scope_type, scope_id))

            inserted = conn.execute(text("""
                INSERT INTO geolink_budget_reservations
                (reservation_id,task_id,amount_minor,currency,quote_ref,state,created_at,updated_at)
                VALUES (:id,:task,:amount,:currency,:quote,'reserved',:now,:now)
                ON CONFLICT(reservation_id) DO NOTHING RETURNING *
            """), {"id": reservation_id, "task": task_id, "amount": amount_minor,
                   "currency": currency, "quote": quote_ref, "now": now}).mappings().first()
            if inserted is None:
                existing = conn.execute(text("""
                    SELECT * FROM geolink_budget_reservations WHERE reservation_id=:id FOR UPDATE
                """), {"id": reservation_id}).mappings().one()
                old_scopes = tuple(tuple(row) for row in conn.execute(text("""
                    SELECT scope_type,scope_id FROM geolink_budget_reservation_scopes
                    WHERE reservation_id=:id ORDER BY scope_type,scope_id
                """), {"id": reservation_id}).all())
                if (existing["task_id"], existing["amount_minor"], existing["currency"],
                    existing["quote_ref"], old_scopes) != (
                    task_id, amount_minor, currency, quote_ref, normalized_scopes
                ):
                    raise BudgetConflict("reservation_id was reused with different terms")
                return self._dict(existing)

            for scope_type, scope_id in accounts:
                conn.execute(text("""
                    UPDATE geolink_budget_accounts
                    SET reserved_minor=reserved_minor+:amount,updated_at=:now
                    WHERE scope_type=:type AND scope_id=:id
                """), {"amount": amount_minor, "now": now, "type": scope_type, "id": scope_id})
                conn.execute(text("""
                    INSERT INTO geolink_budget_reservation_scopes
                    (reservation_id,scope_type,scope_id) VALUES (:reservation,:type,:id)
                """), {"reservation": reservation_id, "type": scope_type, "id": scope_id})
            return self._dict(inserted)

    def settle(self, reservation_id: str, *, actual_minor: int, settlement_ref: str) -> dict[str, Any]:
        reservation_id = self._identifier(reservation_id, "reservation_id")
        actual_minor = self._amount(actual_minor, "actual_minor", allow_zero=True)
        settlement_ref = self._identifier(settlement_ref, "settlement_ref")
        now = self._now()
        with self.engine.begin() as conn:
            row = conn.execute(text("""
                SELECT * FROM geolink_budget_reservations
                WHERE reservation_id=:id FOR UPDATE
            """), {"id": reservation_id}).mappings().first()
            if row is None:
                raise BudgetUnavailable("reservation was not found")
            if row["state"] in {"settled", "settled_overrun"}:
                if row["actual_minor"] == actual_minor and row["settlement_ref"] == settlement_ref:
                    return self._dict(row)
                raise BudgetConflict("reservation was already settled with different values")
            if row["state"] != "reserved":
                raise BudgetConflict("only reserved amounts can be settled")
            scopes = conn.execute(text("""
                SELECT scope_type,scope_id FROM geolink_budget_reservation_scopes
                WHERE reservation_id=:id ORDER BY scope_type,scope_id
            """), {"id": reservation_id}).mappings().all()
            for scope in scopes:
                account = conn.execute(text("""
                    SELECT spent_minor,reserved_minor FROM geolink_budget_accounts
                    WHERE scope_type=:type AND scope_id=:id FOR UPDATE
                """), {"type": scope["scope_type"], "id": scope["scope_id"]}).mappings().first()
                if account is None or actual_minor > _MAX_AMOUNT - account["spent_minor"]:
                    raise BudgetConflict("settlement exceeds the ledger's safe integer range")
                if account["reserved_minor"] < row["amount_minor"]:
                    raise BudgetConflict("reserved budget invariant was violated")
                conn.execute(text("""
                    UPDATE geolink_budget_accounts
                    SET reserved_minor=reserved_minor-:reserved,spent_minor=spent_minor+:actual,updated_at=:now
                    WHERE scope_type=:type AND scope_id=:id
                """), {"reserved": row["amount_minor"], "actual": actual_minor, "now": now,
                       "type": scope["scope_type"], "id": scope["scope_id"]})
            state = "settled_overrun" if actual_minor > row["amount_minor"] else "settled"
            conn.execute(text("""
                UPDATE geolink_budget_reservations
                SET state=:state,actual_minor=:actual,settlement_ref=:ref,updated_at=:now
                WHERE reservation_id=:id
            """), {"state": state, "actual": actual_minor, "ref": settlement_ref,
                   "now": now, "id": reservation_id})
            updated = conn.execute(text("""
                SELECT * FROM geolink_budget_reservations WHERE reservation_id=:id
            """), {"id": reservation_id}).mappings().one()
            return self._dict(updated)

    def release(self, reservation_id: str, *, reason_code: str) -> dict[str, Any]:
        reservation_id = self._identifier(reservation_id, "reservation_id")
        reason_code = self._identifier(reason_code, "reason_code")
        now = self._now()
        with self.engine.begin() as conn:
            row = conn.execute(text("""
                SELECT * FROM geolink_budget_reservations
                WHERE reservation_id=:id FOR UPDATE
            """), {"id": reservation_id}).mappings().first()
            if row is None:
                raise BudgetUnavailable("reservation was not found")
            if row["state"] == "released" and row["release_reason"] == reason_code:
                return self._dict(row)
            if row["state"] != "reserved":
                raise BudgetConflict("only reserved amounts can be released")
            scopes = conn.execute(text("""
                SELECT scope_type,scope_id FROM geolink_budget_reservation_scopes
                WHERE reservation_id=:id ORDER BY scope_type,scope_id
            """), {"id": reservation_id}).mappings().all()
            for scope in scopes:
                account = conn.execute(text("""
                    SELECT reserved_minor FROM geolink_budget_accounts
                    WHERE scope_type=:type AND scope_id=:id FOR UPDATE
                """), {"type": scope["scope_type"], "id": scope["scope_id"]}).mappings().first()
                if account is None or account["reserved_minor"] < row["amount_minor"]:
                    raise BudgetConflict("reserved budget invariant was violated")
                conn.execute(text("""
                    UPDATE geolink_budget_accounts
                    SET reserved_minor=reserved_minor-:amount,updated_at=:now
                    WHERE scope_type=:type AND scope_id=:id
                """), {"amount": row["amount_minor"], "now": now,
                       "type": scope["scope_type"], "id": scope["scope_id"]})
            conn.execute(text("""
                UPDATE geolink_budget_reservations
                SET state='released',release_reason=:reason,updated_at=:now
                WHERE reservation_id=:id
            """), {"reason": reason_code, "now": now, "id": reservation_id})
            updated = conn.execute(text("""
                SELECT * FROM geolink_budget_reservations WHERE reservation_id=:id
            """), {"id": reservation_id}).mappings().one()
            return self._dict(updated)

    def summary(self, *, scope_type: str, scope_id: str) -> dict[str, Any]:
        if scope_type not in _SCOPES:
            raise ValueError("scope_type must be project or run")
        self._identifier(scope_id, "scope_id")
        with self.engine.connect() as conn:
            row = conn.execute(text("""
                SELECT * FROM geolink_budget_accounts
                WHERE scope_type=:type AND scope_id=:id
            """), {"type": scope_type, "id": scope_id}).mappings().first()
        if row is None:
            raise BudgetUnavailable(f"no configured {scope_type} budget")
        result = self._dict(row)
        result["available_minor"] = result["limit_minor"] - result["spent_minor"] - result["reserved_minor"]
        result["over_budget"] = result["spent_minor"] > result["limit_minor"]
        return result

    def close(self) -> None:
        self.engine.dispose()
