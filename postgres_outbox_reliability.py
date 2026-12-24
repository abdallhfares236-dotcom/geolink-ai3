"""Reliable PostgreSQL outbox dispatch with bounded retry and dead-letter handling.

Use this dispatcher instead of the store's basic claim/ack methods when delivery
needs bounded retries and operator-visible dead letters. Error details are reduced
to validated codes; raw exception text and payloads are never written to the audit log.
"""
from __future__ import annotations

import math
import re
from typing import Any

from sqlalchemy import text

from postgres_institutional_state import InstitutionalStateConflict, PostgreSQLInstitutionalStateStore

_ERROR_CODE = re.compile(r"^[a-z][a-z0-9_]{1,79}$")


class PostgreSQLOutboxReliability:
    """Fenced outbox dispatcher with exponential retry and audited manual replay."""

    def __init__(self, store: PostgreSQLInstitutionalStateStore) -> None:
        if not isinstance(store, PostgreSQLInstitutionalStateStore):
            raise TypeError("store must be a PostgreSQLInstitutionalStateStore")
        self.store = store
        with self.store.engine.begin() as conn:
            conn.execute(text("""
                ALTER TABLE geolink_control_outbox
                ADD COLUMN IF NOT EXISTS dead_letter_at TIMESTAMPTZ
            """))
            conn.execute(text("""
                ALTER TABLE geolink_control_outbox
                ADD COLUMN IF NOT EXISTS last_error_code VARCHAR(80)
            """))
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_outbox_operator_events (
                    event_id BIGSERIAL PRIMARY KEY,
                    outbox_event_id VARCHAR(120) NOT NULL
                        REFERENCES geolink_control_outbox(event_id),
                    operator_id VARCHAR(120) NOT NULL,
                    action VARCHAR(24) NOT NULL CHECK (action IN ('requeued')),
                    reason_code VARCHAR(80) NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                )
            """))
            conn.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_geolink_outbox_dead_letters
                ON geolink_control_outbox(dead_letter_at,created_at)
            """))
            conn.execute(text("""
                CREATE OR REPLACE FUNCTION geolink_reject_outbox_operator_event_mutation()
                RETURNS trigger LANGUAGE plpgsql AS 'BEGIN
                    RAISE EXCEPTION ''outbox operator events are append-only'';
                END;'
            """))
            conn.execute(text(
                "DROP TRIGGER IF EXISTS trg_geolink_outbox_operator_events_immutable "
                "ON geolink_outbox_operator_events"
            ))
            conn.execute(text("""
                CREATE TRIGGER trg_geolink_outbox_operator_events_immutable
                BEFORE UPDATE OR DELETE ON geolink_outbox_operator_events
                FOR EACH ROW EXECUTE FUNCTION geolink_reject_outbox_operator_event_mutation()
            """))

    @staticmethod
    def _bounded_integer(value: Any, name: str, minimum: int, maximum: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
            raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")
        return value

    @staticmethod
    def retry_delay_seconds(attempt: int, *, base_seconds: int = 2, cap_seconds: int = 3600) -> int:
        attempt = PostgreSQLOutboxReliability._bounded_integer(attempt, "attempt", 1, 20)
        base_seconds = PostgreSQLOutboxReliability._bounded_integer(base_seconds, "base_seconds", 1, 300)
        cap_seconds = PostgreSQLOutboxReliability._bounded_integer(cap_seconds, "cap_seconds", 1, 86400)
        return min(cap_seconds, base_seconds * (2 ** (attempt - 1)))

    def claim(
        self, *, owner_id: str, limit: int = 20, lease_seconds: float = 30,
        max_attempts: int = 5,
    ) -> list[dict[str, Any]]:
        owner_id = self.store._identifier(owner_id, "owner_id")
        limit = self._bounded_integer(limit, "limit", 1, 100)
        max_attempts = self._bounded_integer(max_attempts, "max_attempts", 1, 20)
        lease_seconds = self.store._lease_seconds(lease_seconds)
        with self.store.engine.begin() as conn:
            # A worker can crash without calling fail(); dead-letter an expired
            # final claim so retries remain bounded even across process loss.
            conn.execute(text("""
                UPDATE geolink_control_outbox
                SET dead_letter_at=clock_timestamp(),
                    last_error_code='lease_expired_max_attempts',
                    locked_by=NULL,lock_expires_at=NULL
                WHERE delivered_at IS NULL AND dead_letter_at IS NULL
                  AND attempts >= :max_attempts
                  AND lock_expires_at IS NOT NULL
                  AND lock_expires_at <= clock_timestamp()
            """), {"max_attempts": max_attempts})
            rows = conn.execute(text("""
                SELECT event_id FROM geolink_control_outbox
                WHERE delivered_at IS NULL AND dead_letter_at IS NULL
                  AND attempts < :max_attempts
                  AND available_at <= clock_timestamp()
                  AND (lock_expires_at IS NULL OR lock_expires_at <= clock_timestamp())
                ORDER BY created_at,event_id
                LIMIT :limit FOR UPDATE SKIP LOCKED
            """), {"limit": limit, "max_attempts": max_attempts}).all()
            claimed = []
            for (event_id,) in rows:
                row = conn.execute(text("""
                    UPDATE geolink_control_outbox
                    SET locked_by=:owner,lock_generation=COALESCE(lock_generation,0)+1,
                        lock_expires_at=clock_timestamp() + (:seconds * INTERVAL '1 second'),
                        attempts=attempts+1
                    WHERE event_id=:event_id AND dead_letter_at IS NULL
                    RETURNING event_id,aggregate_id,event_type,payload_json,attempts,lock_generation
                """), {
                    "owner": owner_id, "seconds": lease_seconds, "event_id": event_id,
                }).mappings().one()
                claimed.append(dict(row))
            return claimed

    def fail(
        self, *, event_id: str, owner_id: str, lock_generation: int,
        error_code: str, max_attempts: int = 5,
        base_delay_seconds: int = 2, max_delay_seconds: int = 3600,
    ) -> dict[str, Any]:
        event_id = self.store._identifier(event_id, "event_id")
        owner_id = self.store._identifier(owner_id, "owner_id")
        lock_generation = self._bounded_integer(lock_generation, "lock_generation", 1, 2**63 - 1)
        max_attempts = self._bounded_integer(max_attempts, "max_attempts", 1, 20)
        if not isinstance(error_code, str) or not _ERROR_CODE.fullmatch(error_code):
            raise ValueError("error_code must be a short lowercase machine-readable code")
        with self.store.engine.begin() as conn:
            row = conn.execute(text("""
                SELECT attempts FROM geolink_control_outbox
                WHERE event_id=:event_id AND locked_by=:owner
                  AND lock_generation=:generation AND delivered_at IS NULL
                  AND dead_letter_at IS NULL AND lock_expires_at > clock_timestamp()
                FOR UPDATE
            """), {
                "event_id": event_id, "owner": owner_id, "generation": lock_generation,
            }).mappings().first()
            if row is None:
                return {"accepted": False, "status": "stale_or_unowned"}
            attempts = row["attempts"]
            if attempts >= max_attempts:
                conn.execute(text("""
                    UPDATE geolink_control_outbox
                    SET dead_letter_at=clock_timestamp(),last_error_code=:error,
                        locked_by=NULL,lock_expires_at=NULL
                    WHERE event_id=:event_id
                """), {"event_id": event_id, "error": error_code})
                return {"accepted": True, "status": "dead_lettered", "attempts": attempts}
            delay = self.retry_delay_seconds(
                attempts, base_seconds=base_delay_seconds, cap_seconds=max_delay_seconds,
            )
            conn.execute(text("""
                UPDATE geolink_control_outbox
                SET available_at=clock_timestamp() + (:delay * INTERVAL '1 second'),
                    last_error_code=:error,locked_by=NULL,lock_expires_at=NULL
                WHERE event_id=:event_id
            """), {"event_id": event_id, "delay": delay, "error": error_code})
            return {
                "accepted": True, "status": "retry_scheduled",
                "attempts": attempts, "retry_after_seconds": delay,
            }

    def list_dead_letters(self, *, limit: int = 100) -> list[dict[str, Any]]:
        limit = self._bounded_integer(limit, "limit", 1, 500)
        with self.store.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT event_id,aggregate_id,event_type,payload_json,attempts,
                       last_error_code,dead_letter_at,created_at
                FROM geolink_control_outbox
                WHERE dead_letter_at IS NOT NULL
                ORDER BY dead_letter_at,event_id LIMIT :limit
            """), {"limit": limit}).mappings().all()
        return [dict(row) for row in rows]

    def requeue_dead_letter(
        self, *, event_id: str, operator_id: str, reason_code: str,
    ) -> bool:
        event_id = self.store._identifier(event_id, "event_id")
        operator_id = self.store._identifier(operator_id, "operator_id")
        if not isinstance(reason_code, str) or not _ERROR_CODE.fullmatch(reason_code):
            raise ValueError("reason_code must be a short lowercase machine-readable code")
        with self.store.engine.begin() as conn:
            changed = conn.execute(text("""
                UPDATE geolink_control_outbox
                SET dead_letter_at=NULL,attempts=0,last_error_code=NULL,
                    available_at=clock_timestamp(),locked_by=NULL,lock_expires_at=NULL
                WHERE event_id=:event_id AND dead_letter_at IS NOT NULL
                  AND delivered_at IS NULL
            """), {"event_id": event_id})
            if changed.rowcount != 1:
                return False
            conn.execute(text("""
                INSERT INTO geolink_outbox_operator_events
                    (outbox_event_id,operator_id,action,reason_code)
                VALUES (:event_id,:operator,'requeued',:reason)
            """), {"event_id": event_id, "operator": operator_id, "reason": reason_code})
            return True
