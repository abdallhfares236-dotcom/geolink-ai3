"""PostgreSQL-backed multi-host task queue with SKIP LOCKED claims and fenced leases.

Requires SQLAlchemy 2.x and psycopg 3. The database URL must be supplied by trusted
deployment configuration (GEOLINK_DATABASE_URL), never by a task payload.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any
from uuid import uuid4

from sqlalchemy import create_engine, text, event
from sqlalchemy.engine import Engine

from task_queue import LeaseError, TaskQueueError

_OUTBOX_ERROR_TYPE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,119}$")
_OUTBOX_REASON_CODE = re.compile(r"^[a-z][a-z0-9_]{0,79}$")


class PostgreSQLTaskQueue:
    """Shared queue for multiple worker hosts; claims are serialized per job row."""

    def __init__(self, database_url: str, max_payload_bytes: int = 256 * 1024,
                 *, engine: Engine | None = None) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
            raise ValueError("PostgreSQLTaskQueue requires a PostgreSQL URL")
        self.max_payload_bytes = max(1024, min(int(max_payload_bytes), 1024 * 1024))
        normalized_url = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace("postgresql://", "postgresql+psycopg://", 1)
        self.engine = engine or create_engine(normalized_url, pool_pre_ping=True, future=True)
        self._initialize()

    def _initialize(self) -> None:
        ddl = """
        CREATE TABLE IF NOT EXISTS geolink_jobs (
            id VARCHAR(32) PRIMARY KEY,
            task_type VARCHAR(100) NOT NULL,
            payload_json TEXT NOT NULL,
            status VARCHAR(16) NOT NULL CHECK(status IN ('queued','running','completed','failed')),
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL,
            available_at DOUBLE PRECISION NOT NULL,
            lease_owner VARCHAR(120),
            lease_until DOUBLE PRECISION,
            lease_token VARCHAR(120),
            result_json TEXT,
            last_error VARCHAR(1000),
            idempotency_key VARCHAR(200) UNIQUE,
            created_at DOUBLE PRECISION NOT NULL,
            updated_at DOUBLE PRECISION NOT NULL
        )
        """
        outbox_ddl = """
        CREATE TABLE IF NOT EXISTS geolink_agent_evaluation_outbox (
            event_id VARCHAR(200) PRIMARY KEY,
            agent_id VARCHAR(120) NOT NULL,
            source VARCHAR(40) NOT NULL CHECK (source IN ('mock_simulation','production_task')),
            passed BOOLEAN NOT NULL,
            verified BOOLEAN NOT NULL DEFAULT FALSE CHECK (verified IS FALSE),
            evidence_ref TEXT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL,
            delivered_at DOUBLE PRECISION,
            claim_token VARCHAR(120),
            claim_owner VARCHAR(120),
            claimed_until DOUBLE PRECISION,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 8,
            available_at DOUBLE PRECISION NOT NULL DEFAULT 0,
            dead_lettered_at DOUBLE PRECISION,
            last_error_type VARCHAR(120),
            CONSTRAINT ck_geolink_eval_outbox_attempts_nonnegative CHECK (attempts >= 0),
            CONSTRAINT ck_geolink_eval_outbox_max_attempts CHECK (max_attempts BETWEEN 1 AND 20)
        )
        """
        with self.engine.begin() as conn:
            conn.execute(text(ddl))
            conn.execute(text(outbox_ddl))
            conn.execute(text("ALTER TABLE geolink_agent_evaluation_outbox ADD COLUMN IF NOT EXISTS claim_owner VARCHAR(120)"))
            conn.execute(text("ALTER TABLE geolink_agent_evaluation_outbox ADD COLUMN IF NOT EXISTS available_at DOUBLE PRECISION NOT NULL DEFAULT 0"))
            conn.execute(text("ALTER TABLE geolink_agent_evaluation_outbox ADD COLUMN IF NOT EXISTS max_attempts INTEGER NOT NULL DEFAULT 8"))
            conn.execute(text("ALTER TABLE geolink_agent_evaluation_outbox ADD COLUMN IF NOT EXISTS dead_lettered_at DOUBLE PRECISION"))
            for constraint_name, expression in (
                ("ck_geolink_eval_outbox_attempts_nonnegative", "attempts >= 0"),
                ("ck_geolink_eval_outbox_max_attempts", "max_attempts BETWEEN 1 AND 20"),
            ):
                exists = conn.execute(text("""
                    SELECT 1 FROM pg_constraint
                    WHERE conname=:name AND conrelid=to_regclass(:table_name)
                """), {"name": constraint_name, "table_name": "geolink_agent_evaluation_outbox"}).first()
                if exists is None:
                    conn.execute(text(
                        f"ALTER TABLE geolink_agent_evaluation_outbox "
                        f"ADD CONSTRAINT {constraint_name} CHECK ({expression}) NOT VALID"
                    ))
                conn.execute(text(
                    f"ALTER TABLE geolink_agent_evaluation_outbox "
                    f"VALIDATE CONSTRAINT {constraint_name}"
                ))
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_evaluation_outbox_operator_events (
                    event_id BIGSERIAL PRIMARY KEY,
                    outbox_event_id VARCHAR(200) NOT NULL
                        REFERENCES geolink_agent_evaluation_outbox(event_id),
                    operator_id VARCHAR(120) NOT NULL,
                    action VARCHAR(24) NOT NULL CHECK (action IN ('requeued')),
                    reason_code VARCHAR(80) NOT NULL,
                    created_at DOUBLE PRECISION NOT NULL
                )
            """))
            conn.execute(text("""
                CREATE OR REPLACE FUNCTION geolink_reject_evaluation_outbox_audit_mutation()
                RETURNS trigger LANGUAGE plpgsql AS 'BEGIN
                    RAISE EXCEPTION ''evaluation outbox operator audit is append-only'';
                END;'
            """))
            conn.execute(text(
                "DROP TRIGGER IF EXISTS trg_geolink_evaluation_outbox_audit_immutable "
                "ON geolink_evaluation_outbox_operator_events"
            ))
            conn.execute(text("""
                CREATE TRIGGER trg_geolink_evaluation_outbox_audit_immutable
                BEFORE UPDATE OR DELETE ON geolink_evaluation_outbox_operator_events
                FOR EACH ROW EXECUTE FUNCTION geolink_reject_evaluation_outbox_audit_mutation()
            """))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS idx_geolink_evaluation_outbox_dead "
                "ON geolink_agent_evaluation_outbox(dead_lettered_at, created_at)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS idx_geolink_evaluation_outbox_pending "
                "ON geolink_agent_evaluation_outbox(delivered_at, claimed_until, created_at)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS idx_geolink_jobs_ready "
                "ON geolink_jobs(status, available_at, created_at)"
            ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS idx_geolink_jobs_lease "
                "ON geolink_jobs(status, lease_until)"
            ))

    @staticmethod
    def _decode(row: Any, *, include_lease_token: bool = False) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        token = item.pop("lease_token", None)
        if include_lease_token:
            item["lease_token"] = token
        item["payload"] = json.loads(item.pop("payload_json"))
        raw_result = item.pop("result_json")
        item["result"] = json.loads(raw_result) if raw_result is not None else None
        return item

    @staticmethod
    def _validate_token(token: str | None) -> None:
        if not isinstance(token, str) or not token.strip() or len(token) > 120:
            raise LeaseError("a valid fencing lease_token is required")

    @staticmethod
    def _lease_seconds(value: float) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ValueError("lease_seconds must be a finite number")
        return max(1.0, min(float(value), 3600.0))

    def enqueue(self, task_type: str, payload: dict[str, Any], *, idempotency_key: str | None = None,
                max_attempts: int = 3, delay_seconds: float = 0) -> dict[str, Any]:
        if not isinstance(task_type, str) or not task_type.strip() or len(task_type) > 100:
            raise ValueError("task_type must be a non-empty string of at most 100 characters")
        if not isinstance(payload, dict):
            raise ValueError("payload must be a JSON object")
        if idempotency_key is not None and (
            not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200
        ):
            raise ValueError("invalid idempotency_key")
        if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20")
        if isinstance(delay_seconds, bool) or not isinstance(delay_seconds, (int, float)) or not math.isfinite(float(delay_seconds)):
            raise ValueError("delay_seconds must be finite")
        try:
            payload_json = json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise ValueError("payload must contain JSON-compatible values") from exc
        if len(payload_json.encode("utf-8")) > self.max_payload_bytes:
            raise ValueError("payload exceeds configured size limit")
        job_id = uuid4().hex
        with self.engine.begin() as conn:
            # Use the database clock so workers on hosts with clock skew agree on leases.
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            values = dict(id=job_id, task_type=task_type.strip(), payload_json=payload_json,
                          max_attempts=max_attempts, available_at=now + max(0.0, float(delay_seconds)),
                          idempotency_key=idempotency_key, created_at=now, updated_at=now)
            if idempotency_key is None:
                row = conn.execute(text("""
                    INSERT INTO geolink_jobs
                    (id,task_type,payload_json,status,attempts,max_attempts,available_at,idempotency_key,created_at,updated_at)
                    VALUES (:id,:task_type,:payload_json,'queued',0,:max_attempts,:available_at,:idempotency_key,:created_at,:updated_at)
                    RETURNING *
                """), values).mappings().one()
                created = True
            else:
                row = conn.execute(text("""
                    INSERT INTO geolink_jobs
                    (id,task_type,payload_json,status,attempts,max_attempts,available_at,idempotency_key,created_at,updated_at)
                    VALUES (:id,:task_type,:payload_json,'queued',0,:max_attempts,:available_at,:idempotency_key,:created_at,:updated_at)
                    ON CONFLICT (idempotency_key) DO NOTHING RETURNING *
                """), values).mappings().first()
                created = row is not None
                if row is None:
                    row = conn.execute(text(
                        "SELECT * FROM geolink_jobs WHERE idempotency_key=:key FOR SHARE"
                    ), {"key": idempotency_key}).mappings().one()
                    if row["task_type"] != task_type.strip() or row["payload_json"] != payload_json:
                        raise TaskQueueError("idempotency key was reused with different task content")
            return {"created": created, "job": self._decode(row)}

    def claim_next(self, worker_id: str, lease_seconds: float = 60.0,
                   task_types: list[str] | tuple[str, ...] | None = None) -> dict[str, Any] | None:
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 120:
            raise ValueError("worker_id must be a non-empty string of at most 120 characters")
        lease = self._lease_seconds(lease_seconds)
        if task_types is not None:
            if not isinstance(task_types, (list, tuple)) or not task_types or any(
                not isinstance(x, str) or not x.strip() for x in task_types
            ):
                raise ValueError("task_types must be a non-empty list of strings")
            task_types = tuple(dict.fromkeys(x.strip() for x in task_types))
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            conn.execute(text("""
                UPDATE geolink_jobs SET status='failed', lease_owner=NULL, lease_until=NULL,
                    lease_token=NULL, last_error='worker lease expired; retry limit reached', updated_at=:now
                WHERE status='running' AND lease_until <= :now AND attempts >= max_attempts
            """), {"now": now})
            type_clause = ""
            params: dict[str, Any] = {"now": now}
            if task_types is not None:
                type_clause = " AND task_type = ANY(:task_types)"
                params["task_types"] = list(task_types)
            row = conn.execute(text(f"""
                SELECT * FROM geolink_jobs
                WHERE ((status='queued' AND available_at <= :now)
                    OR (status='running' AND lease_until <= :now AND attempts < max_attempts))
                {type_clause}
                ORDER BY available_at, created_at
                LIMIT 1 FOR UPDATE SKIP LOCKED
            """), params).mappings().first()
            if row is None:
                return None
            token = uuid4().hex
            updated = conn.execute(text("""
                UPDATE geolink_jobs SET status='running', attempts=attempts+1,
                    lease_owner=:owner, lease_until=:until, lease_token=:token, updated_at=:now
                WHERE id=:id RETURNING *
            """), {"owner": worker_id.strip(), "until": now + lease, "token": token,
                   "now": now, "id": row["id"]}).mappings().one()
            return self._decode(updated, include_lease_token=True)

    def heartbeat(self, job_id: str, worker_id: str, lease_seconds: float = 60.0,
                  *, lease_token: str | None = None) -> bool:
        self._validate_token(lease_token)
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            result = conn.execute(text("""
                UPDATE geolink_jobs SET lease_until=:until, updated_at=:now
                WHERE id=:id AND status='running' AND lease_owner=:owner
                  AND lease_token=:token AND lease_until > :now
            """), {"until": now + self._lease_seconds(lease_seconds), "now": now,
                   "id": job_id, "owner": worker_id, "token": lease_token})
            return result.rowcount == 1

    def complete(self, job_id: str, worker_id: str, result: Any = None,
                 *, lease_token: str | None = None) -> dict[str, Any]:
        self._validate_token(lease_token)
        try:
            result_json = json.dumps(result, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("result must be JSON-compatible") from exc
        if len(result_json.encode("utf-8")) > self.max_payload_bytes:
            raise ValueError("result exceeds configured size limit")
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            row = conn.execute(text("""
                UPDATE geolink_jobs SET status='completed', result_json=:result,
                    lease_owner=NULL, lease_until=NULL, lease_token=NULL, updated_at=:now
                WHERE id=:id AND status='running' AND lease_owner=:owner
                  AND lease_token=:token AND lease_until > :now RETURNING *
            """), {"result": result_json, "now": now, "id": job_id,
                   "owner": worker_id, "token": lease_token}).mappings().first()
            if row is None:
                raise LeaseError("worker does not own a valid lease for this job")
            return self._decode(row)

    @staticmethod
    def _validate_outcome_metadata(outcome: dict[str, Any]) -> tuple[str, str]:
        if not isinstance(outcome, dict):
            raise ValueError("outcome metadata must be an object")
        agent_id = outcome.get("agent_id")
        source = outcome.get("source")
        if not isinstance(agent_id, str) or not agent_id.strip() or len(agent_id) > 120:
            raise ValueError("outcome agent_id must be a non-empty string of at most 120 characters")
        if source not in {"mock_simulation", "production_task"}:
            raise ValueError("unsupported worker outcome source")
        return agent_id.strip(), source

    @staticmethod
    def _insert_evaluation_outbox(conn: Any, job_id: str, outcome: dict[str, Any], passed: bool, now: float) -> str:
        agent_id, source = PostgreSQLTaskQueue._validate_outcome_metadata(outcome)
        event_id = f"worker-outcome:{job_id}"
        conn.execute(text("""
            INSERT INTO geolink_agent_evaluation_outbox
                (event_id, agent_id, source, passed, verified, evidence_ref, created_at)
            VALUES (:event_id, :agent_id, :source, :passed, FALSE, :evidence_ref, :created_at)
            ON CONFLICT (event_id) DO NOTHING
        """), {
            "event_id": event_id,
            "agent_id": agent_id,
            "source": source,
            "passed": passed,
            "evidence_ref": f"queue://jobs/{job_id}",
            "created_at": now,
        })
        return event_id

    def complete_with_outcome(
        self, job_id: str, worker_id: str, result: Any = None, *,
        lease_token: str | None = None, outcome: dict[str, Any],
    ) -> dict[str, Any]:
        """Complete a job and append its unverified outcome in the same transaction."""
        self._validate_token(lease_token)
        result_json = json.dumps(result, ensure_ascii=False, allow_nan=False)
        if len(result_json.encode("utf-8")) > self.max_payload_bytes:
            raise ValueError("result exceeds configured size limit")
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            row = conn.execute(text("""
                UPDATE geolink_jobs SET status='completed', result_json=:result,
                    lease_owner=NULL, lease_until=NULL, lease_token=NULL, updated_at=:now
                WHERE id=:id AND status='running' AND lease_owner=:owner
                  AND lease_token=:token AND lease_until > :now RETURNING *
            """), {"result": result_json, "now": now, "id": job_id,
                   "owner": worker_id, "token": lease_token}).mappings().first()
            if row is None:
                raise LeaseError("worker does not own a valid lease for this job")
            self._insert_evaluation_outbox(conn, job_id, outcome, True, now)
            return self._decode(row)

    def fail_with_outcome(
        self, job_id: str, worker_id: str, error: str, *, outcome: dict[str, Any],
        retry_delay_seconds: float = 0, retryable: bool = True,
        lease_token: str | None = None,
    ) -> dict[str, Any]:
        """Persist a final failure outcome atomically; retryable attempts emit no final event."""
        self._validate_token(lease_token)
        if not isinstance(retryable, bool):
            raise ValueError("retryable must be a boolean")
        if isinstance(retry_delay_seconds, bool) or not isinstance(retry_delay_seconds, (int, float)) or not math.isfinite(float(retry_delay_seconds)):
            raise ValueError("retry_delay_seconds must be finite")
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            row = conn.execute(text("""
                SELECT attempts,max_attempts FROM geolink_jobs
                WHERE id=:id AND status='running' AND lease_owner=:owner
                  AND lease_token=:token AND lease_until > :now FOR UPDATE
            """), {"id": job_id, "owner": worker_id, "token": lease_token, "now": now}).mappings().first()
            if row is None:
                raise LeaseError("worker does not own a valid lease for this job")
            retry = retryable and row["attempts"] < row["max_attempts"]
            status = "queued" if retry else "failed"
            updated = conn.execute(text("""
                UPDATE geolink_jobs SET status=:status, available_at=:available,
                    last_error=:error, lease_owner=NULL, lease_until=NULL, lease_token=NULL, updated_at=:now
                WHERE id=:id RETURNING *
            """), {"status": status, "available": now + max(0.0, float(retry_delay_seconds)),
                   "error": str(error)[:1000], "now": now, "id": job_id}).mappings().one()
            if status == "failed":
                self._insert_evaluation_outbox(conn, job_id, outcome, False, now)
            return self._decode(updated)

    def claim_evaluation_outbox(
        self, worker_id: str, *, limit: int = 25, lease_seconds: float = 60.0,
    ) -> list[dict[str, Any]]:
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 120:
            raise ValueError("worker_id must be a non-empty string of at most 120 characters")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        lease = self._lease_seconds(lease_seconds)
        token = uuid4().hex
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            # Expire final claims left behind by crashed workers before selecting work.
            conn.execute(text("""
                UPDATE geolink_agent_evaluation_outbox
                SET dead_lettered_at=:now, claim_token=NULL, claim_owner=NULL,
                    claimed_until=NULL
                WHERE delivered_at IS NULL AND dead_lettered_at IS NULL
                  AND attempts >= max_attempts
                  AND (claimed_until IS NULL OR claimed_until <= :now)
            """), {"now": now})
            rows = conn.execute(text("""
                WITH pending AS (
                    SELECT event_id FROM geolink_agent_evaluation_outbox
                    WHERE delivered_at IS NULL AND dead_lettered_at IS NULL
                      AND available_at <= :now AND attempts < max_attempts
                      AND (claimed_until IS NULL OR claimed_until <= :now)
                    ORDER BY created_at, event_id
                    FOR UPDATE SKIP LOCKED
                    LIMIT :limit
                )
                UPDATE geolink_agent_evaluation_outbox AS outbox
                SET claim_token=:token, claim_owner=:owner,
                    claimed_until=:until, attempts=outbox.attempts+1
                FROM pending
                WHERE outbox.event_id=pending.event_id
                RETURNING outbox.*
            """), {
                "now": now, "limit": limit, "token": token,
                "owner": worker_id.strip(), "until": now + lease,
            }).mappings().all()
        return [dict(row) for row in rows]

    def mark_evaluation_outbox_delivered(self, event_id: str, claim_token: str) -> bool:
        with self.engine.begin() as conn:
            result = conn.execute(text("""
                UPDATE geolink_agent_evaluation_outbox
                SET delivered_at=EXTRACT(EPOCH FROM clock_timestamp()),
                    claim_token=NULL, claim_owner=NULL, claimed_until=NULL, last_error_type=NULL
                WHERE event_id=:event_id AND claim_token=:token
                  AND delivered_at IS NULL AND dead_lettered_at IS NULL
                  AND claimed_until > EXTRACT(EPOCH FROM clock_timestamp())
            """), {"event_id": event_id, "token": claim_token})
            return result.rowcount == 1

    def mark_evaluation_outbox_failed(
        self, event_id: str, claim_token: str, error_type: str,
        *, retry_delay_seconds: float | None = None,
    ) -> bool:
        if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 200:
            raise ValueError("event_id must be a non-empty string of at most 200 characters")
        if not isinstance(claim_token, str) or not claim_token.strip() or len(claim_token) > 120:
            raise ValueError("claim_token is required")
        if not isinstance(error_type, str) or not _OUTBOX_ERROR_TYPE.fullmatch(error_type):
            raise ValueError("error_type must be a short exception class name")
        if retry_delay_seconds is not None and (
            isinstance(retry_delay_seconds, bool)
            or not isinstance(retry_delay_seconds, (int, float))
            or not math.isfinite(float(retry_delay_seconds))
            or not 0 <= float(retry_delay_seconds) <= 3600
        ):
            raise ValueError("retry_delay_seconds must be between 0 and 3600")
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            row = conn.execute(text("""
                SELECT attempts,max_attempts FROM geolink_agent_evaluation_outbox
                WHERE event_id=:event_id AND claim_token=:token
                  AND delivered_at IS NULL AND dead_lettered_at IS NULL
                  AND claimed_until > :now
                FOR UPDATE
            """), {"event_id": event_id, "token": claim_token, "now": now}).mappings().first()
            if row is None:
                return False
            attempts, max_attempts = int(row["attempts"]), int(row["max_attempts"])
            if attempts >= max_attempts:
                conn.execute(text("""
                    UPDATE geolink_agent_evaluation_outbox
                    SET dead_lettered_at=:now, claim_token=NULL, claim_owner=NULL,
                        claimed_until=NULL, last_error_type=:error_type
                    WHERE event_id=:event_id AND claim_token=:token
                """), {
                    "now": now, "error_type": error_type,
                    "event_id": event_id, "token": claim_token,
                })
                return True
            delay = (
                float(retry_delay_seconds) if retry_delay_seconds is not None
                else min(3600.0, float(2 ** min(attempts, 11)))
            )
            conn.execute(text("""
                UPDATE geolink_agent_evaluation_outbox
                SET available_at=:available, claim_token=NULL, claim_owner=NULL,
                    claimed_until=NULL, last_error_type=:error_type
                WHERE event_id=:event_id AND claim_token=:token
            """), {
                "available": now + delay, "error_type": error_type,
                "event_id": event_id, "token": claim_token,
            })
            return True

    def list_dead_lettered_evaluation_outbox(self, *, limit: int = 100) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT * FROM geolink_agent_evaluation_outbox
                WHERE dead_lettered_at IS NOT NULL
                ORDER BY dead_lettered_at, event_id LIMIT :limit
            """), {"limit": limit}).mappings().all()
        return [dict(row) for row in rows]

    def requeue_dead_lettered_evaluation_outbox(
        self, event_id: str, *, operator_id: str, reason_code: str,
    ) -> bool:
        if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 200:
            raise ValueError("event_id must be a non-empty string of at most 200 characters")
        if not isinstance(operator_id, str) or not operator_id.strip() or len(operator_id) > 120:
            raise ValueError("operator_id must be a non-empty string of at most 120 characters")
        if not isinstance(reason_code, str) or not _OUTBOX_REASON_CODE.fullmatch(reason_code):
            raise ValueError("reason_code must be a short lowercase machine-readable code")
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            result = conn.execute(text("""
                UPDATE geolink_agent_evaluation_outbox
                SET dead_lettered_at=NULL, attempts=0, available_at=:now,
                    last_error_type=NULL, claim_token=NULL, claim_owner=NULL, claimed_until=NULL
                WHERE event_id=:event_id AND dead_lettered_at IS NOT NULL
                  AND delivered_at IS NULL
            """), {"now": now, "event_id": event_id})
            if result.rowcount != 1:
                return False
            conn.execute(text("""
                INSERT INTO geolink_evaluation_outbox_operator_events
                    (outbox_event_id,operator_id,action,reason_code,created_at)
                VALUES (:event_id,:operator,'requeued',:reason,:now)
            """), {
                "event_id": event_id, "operator": operator_id.strip(),
                "reason": reason_code, "now": now,
            })
            return True

    def list_evaluation_outbox(self, *, limit: int = 100) -> list[dict[str, Any]]:
        safe = max(1, min(int(limit), 500))
        with self.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT * FROM geolink_agent_evaluation_outbox
                ORDER BY created_at, event_id LIMIT :limit
            """), {"limit": safe}).mappings().all()
        return [dict(row) for row in rows]

    def fail(self, job_id: str, worker_id: str, error: str, *, retry_delay_seconds: float = 0,
             retryable: bool = True, lease_token: str | None = None) -> dict[str, Any]:
        self._validate_token(lease_token)
        if not isinstance(retryable, bool):
            raise ValueError("retryable must be a boolean")
        if isinstance(retry_delay_seconds, bool) or not isinstance(retry_delay_seconds, (int, float)) or not math.isfinite(float(retry_delay_seconds)):
            raise ValueError("retry_delay_seconds must be finite")
        with self.engine.begin() as conn:
            now = float(conn.execute(text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")).scalar_one())
            row = conn.execute(text("""
                SELECT attempts,max_attempts FROM geolink_jobs
                WHERE id=:id AND status='running' AND lease_owner=:owner
                  AND lease_token=:token AND lease_until > :now FOR UPDATE
            """), {"id": job_id, "owner": worker_id, "token": lease_token, "now": now}).mappings().first()
            if row is None:
                raise LeaseError("worker does not own a valid lease for this job")
            retry = retryable and row["attempts"] < row["max_attempts"]
            status = "queued" if retry else "failed"
            updated = conn.execute(text("""
                UPDATE geolink_jobs SET status=:status, available_at=:available,
                    last_error=:error, lease_owner=NULL, lease_until=NULL, lease_token=NULL, updated_at=:now
                WHERE id=:id RETURNING *
            """), {"status": status, "available": now + max(0.0, float(retry_delay_seconds)),
                   "error": str(error)[:1000], "now": now, "id": job_id}).mappings().one()
            return self._decode(updated)

    def get_by_task_id(self, task_id: str) -> dict[str, Any] | None:
        """Find a queued model task by its validated nested TaskRequest identity."""
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 128:
            raise ValueError("task_id must be a non-empty string of at most 128 characters")
        with self.engine.connect() as conn:
            row = conn.execute(text("""
                SELECT * FROM geolink_jobs
                WHERE payload_json::jsonb #>> '{task_request,task_id}' = :task_id
                ORDER BY created_at DESC
                LIMIT 1
            """), {"task_id": task_id.strip()}).mappings().first()
        return self._decode(row)

    def promote_task_for_provider_approval(
        self, task_id: str, *, provider: str, model_name: str
    ) -> dict[str, Any]:
        """Move one queued generic task onto a provider-specific approved route."""
        if provider != "openrouter":
            raise ValueError("only the free-only OpenRouter approval route is supported")
        if not isinstance(model_name, str) or not model_name.strip().endswith(":free"):
            raise ValueError("approved OpenRouter model must be an explicit :free model")
        with self.engine.begin() as conn:
            row = conn.execute(text("""
                SELECT * FROM geolink_jobs
                WHERE payload_json::jsonb #>> '{task_request,task_id}' = :task_id
                ORDER BY created_at DESC
                LIMIT 1
                FOR UPDATE
            """), {"task_id": task_id}).mappings().first()
            job = self._decode(row)
            if job is None:
                raise ValueError("task_id does not match a queued task")
            original_route = job.get("task_type")
            if (job.get("status") != "queued" or not isinstance(original_route, str)
                    or not re.fullmatch(r"ai\.task(?:\.[a-z0-9_-]+)*", original_route)
                    or original_route.startswith("ai.task.approved.")):
                raise ValueError("only unapproved queued ai.task specialist routes can be promoted")
            payload = job.get("payload")
            request = payload.get("task_request") if isinstance(payload, dict) else None
            if not isinstance(request, dict) or request.get("task_id") != task_id:
                raise ValueError("queued task request identity is invalid")
            if request.get("task_type") != original_route:
                raise ValueError("queued task request route does not match the queue route")
            if request.get("preferred_provider") not in (None, provider):
                raise ValueError("task is explicitly routed to a different provider")
            if request.get("model_name") not in (None, model_name):
                raise ValueError("approved model does not match the task's explicit model")
            approved_route = "ai.task.approved.openrouter" + original_route[len("ai.task"):]
            request["task_type"] = approved_route
            conn.execute(text("""
                UPDATE geolink_jobs
                SET task_type = :task_type, payload_json = :payload_json, updated_at = EXTRACT(EPOCH FROM clock_timestamp())
                WHERE id = :job_id AND status = 'queued'
            """), {
                "task_type": approved_route,
                "payload_json": json.dumps(payload, sort_keys=True, separators=(",", ":")),
                "job_id": job["id"],
            })
            updated = conn.execute(
                text("SELECT * FROM geolink_jobs WHERE id=:id"),
                {"id": job["id"]},
            ).mappings().first()
        return self._decode(updated)

    def revoke_task_for_provider_approval(self, task_id: str, *, provider: str = "openrouter") -> bool:
        """Return a still-queued approved task to the generic, non-claimable route."""
        if provider != "openrouter":
            raise ValueError("only the free-only OpenRouter approval route is supported")
        with self.engine.begin() as conn:
            row = conn.execute(text("""
                SELECT * FROM geolink_jobs
                WHERE payload_json::jsonb #>> '{task_request,task_id}' = :task_id
                ORDER BY created_at DESC
                LIMIT 1
                FOR UPDATE
            """), {"task_id": task_id}).mappings().first()
            job = self._decode(row)
            if job is None or job.get("status") != "queued":
                return False
            approved_route = job.get("task_type")
            if (not isinstance(approved_route, str)
                    or not re.fullmatch(r"ai\.task\.approved\.openrouter(?:\.[a-z0-9_-]+)*", approved_route)):
                return False
            original_route = "ai.task" + approved_route[len("ai.task.approved.openrouter"):]
            payload = job.get("payload")
            request = payload.get("task_request") if isinstance(payload, dict) else None
            if not isinstance(request, dict) or request.get("task_id") != task_id:
                raise ValueError("approved task request identity is invalid")
            if request.get("task_type") != approved_route:
                raise ValueError("approved task payload route does not match queue route")
            request["task_type"] = original_route
            conn.execute(text("""
                UPDATE geolink_jobs
                SET task_type = :task_type, payload_json = :payload_json, updated_at = EXTRACT(EPOCH FROM clock_timestamp())
                WHERE id = :job_id AND status = 'queued'
            """), {
                "task_type": original_route,
                "payload_json": json.dumps(payload, sort_keys=True, separators=(",", ":")),
                "job_id": job["id"],
            })
        return True

    def get_by_idempotency_key(self, idempotency_key: str) -> dict[str, Any] | None:
        """Look up a durable job by its stable idempotency key."""
        if (not isinstance(idempotency_key, str) or not idempotency_key.strip()
                or len(idempotency_key) > 200):
            raise ValueError("idempotency_key must be a non-empty string of at most 200 characters")
        with self.engine.connect() as conn:
            row = conn.execute(text(
                "SELECT * FROM geolink_jobs WHERE idempotency_key=:key"
            ), {"key": idempotency_key}).mappings().first()
        return self._decode(row)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(text("SELECT * FROM geolink_jobs WHERE id=:id"), {"id": job_id}).mappings().first()
        return self._decode(row)

    def close(self) -> None:
        """Dispose pooled PostgreSQL connections when the worker process shuts down."""
        self.engine.dispose()

    def list_jobs(self, limit: int = 100) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        safe = max(1, min(limit, 500))
        with self.engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT * FROM geolink_jobs ORDER BY created_at DESC LIMIT :limit"
            ), {"limit": safe}).mappings().all()
        return [self._decode(row) for row in rows]


def test_postgres_heartbeat_does_not_revive_lease_after_lock_wait(pg_queue):
    job = pg_queue.enqueue("work.task", {"race": "heartbeat-expiry"})["job"]
    claim = pg_queue.claim_next("host-a", lease_seconds=30)
    assert claim is not None

    statement_started = threading.Event()
    heartbeat_result = []
    heartbeat_errors = []
    heartbeat_statement = {"value": False}

    def observe_statement(_conn, _cursor, statement, _parameters, _context, _executemany):
        normalized = " ".join(statement.upper().split())
        if ("WITH LOCKED AS MATERIALIZED" in normalized
                or "UPDATE GEO_LINK_JOBS SET LEASE_UNTIL" in normalized):
            heartbeat_statement["value"] = True
            statement_started.set()

    event.listen(pg_queue.engine, "before_cursor_execute", observe_statement)
    try:
        with pg_queue.engine.connect() as blocker:
            transaction = blocker.begin()
            blocker.execute(text(
                "SELECT id FROM geolink_jobs WHERE id=:id FOR UPDATE"
            ), {"id": job["id"]})
            blocker.execute(text("""
                UPDATE geolink_jobs
                SET lease_until = EXTRACT(EPOCH FROM clock_timestamp()) + 0.4
                WHERE id = :id
            """), {"id": job["id"]})

            def renew():
                try:
                    heartbeat_result.append(pg_queue.heartbeat(
                        job["id"], "host-a", lease_seconds=30,
                        lease_token=claim["lease_token"],
                    ))
                except Exception as exc:  # surfaced in the main test thread
                    heartbeat_errors.append(exc)

            worker = threading.Thread(target=renew)
            worker.start()
            assert statement_started.wait(timeout=5), "heartbeat did not reach its SQL statement"
            # The heartbeat is now blocked behind our row lock. Let its lease expire.
            import time
            time.sleep(0.6)
            transaction.commit()
            worker.join(timeout=5)
            assert not worker.is_alive(), "heartbeat thread did not finish"
        assert not heartbeat_errors
        assert heartbeat_result == [False]
    finally:
        event.remove(pg_queue.engine, "before_cursor_execute", observe_statement)


@pytest.mark.parametrize("operation", ["complete", "fail"])
def test_postgres_terminal_mutation_rejects_lease_expired_during_row_lock_wait(
    pg_queue, operation
):
    job = pg_queue.enqueue("work.task", {"race": operation + "-expiry"})["job"]
    claim = pg_queue.claim_next("host-a", lease_seconds=30)
    assert claim is not None

    statement_started = threading.Event()
    outcomes = []
    errors = []

    def observe_statement(_conn, _cursor, statement, _parameters, _context, _executemany):
        normalized = " ".join(statement.upper().split())
        if "WITH LOCKED AS MATERIALIZED" in normalized and "UPDATE GEOLINK_JOBS AS JOB" in normalized:
            statement_started.set()

    def mutate():
        try:
            if operation == "complete":
                outcomes.append(pg_queue.complete(
                    job["id"], "host-a", {"late": True},
                    lease_token=claim["lease_token"],
                ))
            else:
                outcomes.append(pg_queue.fail(
                    job["id"], "host-a", "late failure",
                    retryable=True, lease_token=claim["lease_token"],
                ))
        except Exception as exc:
            errors.append(exc)

    event.listen(pg_queue.engine, "before_cursor_execute", observe_statement)
    try:
        with pg_queue.engine.connect() as blocker:
            transaction = blocker.begin()
            blocker.execute(text(
                "SELECT id FROM geolink_jobs WHERE id=:id FOR UPDATE"
            ), {"id": job["id"]})
            blocker.execute(text("""
                UPDATE geolink_jobs
                SET lease_until = EXTRACT(EPOCH FROM clock_timestamp()) + 0.4
                WHERE id = :id
            """), {"id": job["id"]})

            worker = threading.Thread(target=mutate)
            worker.start()
            assert statement_started.wait(timeout=5), f"{operation} did not reach its SQL statement"
            # The terminal mutation is blocked on the row lock until its lease expires.
            import time
            time.sleep(0.6)
            transaction.commit()
            worker.join(timeout=5)
            assert not worker.is_alive(), f"{operation} thread did not finish"
        assert outcomes == []
        assert len(errors) == 1
        assert isinstance(errors[0], LeaseError)
        persisted = pg_queue.get(job["id"])
        assert persisted["status"] == "running"
        assert persisted["lease_until"] is not None
    finally:
        event.remove(pg_queue.engine, "before_cursor_execute", observe_statement)
