"""Append-only, approval-gated workforce lifecycle audit.

This module records human review decisions but never activates executable workers.
A deployment must inject an approval_verifier backed by an authenticated identity
provider (for example, a signed GitHub/enterprise approval receipt). Caller-supplied
actor names are never accepted as proof of identity.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from typing import Any, Callable

from sqlalchemy import text
from sqlalchemy.engine import Engine


ApprovalVerifier = Callable[[Any, str, str], dict[str, str] | None]

_ALLOWED_ACTIONS = {
    "request_changes": "changes_requested",
    "reject": "rejected",
    "approve_staging": "staging_approved",
    "start_retraining": "retraining",
    "retire": "retired",
}
_TRANSITIONS = {
    "proposed": {"request_changes", "reject", "approve_staging", "start_retraining", "retire"},
    "changes_requested": {"reject", "approve_staging", "start_retraining", "retire"},
    "staging_approved": {"request_changes", "start_retraining", "retire"},
    "retraining": {"request_changes", "reject", "approve_staging", "retire"},
    "rejected": set(),
    "retired": set(),
}


class WorkforceLifecycleError(ValueError):
    """Raised when a review decision violates identity or lifecycle policy."""


class WorkforceLifecycleStore:
    """Immutable review-event log with a per-proposal tamper-evident hash chain."""

    def __init__(
        self,
        engine: Engine,
        approval_verifier: ApprovalVerifier | None = None,
        staging_evidence_verifier: Callable[[dict[str, Any]], bool] | None = None,
        *,
        initialize_schema: bool = False,
    ) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("engine must be a SQLAlchemy Engine")
        if approval_verifier is not None and not callable(approval_verifier):
            raise TypeError("approval_verifier must be callable")
        if staging_evidence_verifier is not None and not callable(staging_evidence_verifier):
            raise TypeError("staging_evidence_verifier must be callable")
        if not isinstance(initialize_schema, bool):
            raise TypeError("initialize_schema must be boolean")
        self.engine = engine
        self.approval_verifier = approval_verifier
        self.staging_evidence_verifier = staging_evidence_verifier
        if initialize_schema:
            self.create_schema()

    def create_schema(self) -> None:
        """Explicitly create the test schema; production uses the reviewed SQL migration."""
        with self.engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_workforce_lifecycle_heads (
                    proposal_id VARCHAR(160) PRIMARY KEY,
                    status VARCHAR(32) NOT NULL,
                    last_sequence INTEGER NOT NULL,
                    last_hash VARCHAR(64) NOT NULL
                )
            """))
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_workforce_lifecycle_events (
                    event_id VARCHAR(160) PRIMARY KEY,
                    proposal_id VARCHAR(160) NOT NULL,
                    sequence INTEGER NOT NULL,
                    action VARCHAR(40) NOT NULL,
                    resulting_status VARCHAR(32) NOT NULL,
                    actor_id VARCHAR(200) NOT NULL,
                    receipt_id VARCHAR(200) NOT NULL,
                    receipt_hash VARCHAR(64) NOT NULL,
                    previous_hash VARCHAR(64) NOT NULL,
                    event_hash VARCHAR(64) NOT NULL,
                    details_json TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    UNIQUE(proposal_id, sequence)
                )
            """))

    @staticmethod
    def _canonical(value: dict[str, Any]) -> str:
        try:
            return json.dumps(value, ensure_ascii=False, allow_nan=False,
                              sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise WorkforceLifecycleError("event details must be finite JSON data") from exc

    def record_decision(
        self, *, proposal_id: str, event_id: str, action: str,
        approval_receipt: Any, details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(proposal_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", proposal_id):
            raise WorkforceLifecycleError("invalid proposal_id")
        if not isinstance(event_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", event_id):
            raise WorkforceLifecycleError("invalid event_id")
        if action not in _ALLOWED_ACTIONS:
            raise WorkforceLifecycleError("unsupported lifecycle action")
        if not isinstance(details if details is not None else {}, dict):
            raise WorkforceLifecycleError("details must be a JSON object")
        if self.approval_verifier is None:
            raise WorkforceLifecycleError("trusted approval verifier is not configured")
        identity = self.approval_verifier(approval_receipt, proposal_id, action)
        if not isinstance(identity, dict):
            raise WorkforceLifecycleError("approval receipt was not authenticated")
        actor_id, receipt_id = identity.get("actor_id"), identity.get("receipt_id")
        if (not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200
                or not isinstance(receipt_id, str) or not receipt_id.strip() or len(receipt_id) > 200):
            raise WorkforceLifecycleError("verifier must return trusted actor_id and receipt_id")
        receipt_hash = sha256(self._canonical({"receipt": approval_receipt}).encode()).hexdigest()
        normalized_details = details or {}
        details_json = self._canonical(normalized_details)
        with self.engine.begin() as conn:
            proposal = conn.execute(text("""
                SELECT proposal_id FROM geolink_workforce_proposals
                WHERE proposal_id=:proposal_id
            """), {"proposal_id": proposal_id}).first()
            if proposal is None:
                raise WorkforceLifecycleError("workforce proposal does not exist")
            existing = conn.execute(text("""
                SELECT event_id, proposal_id, action, actor_id, receipt_id, receipt_hash,
                       details_json, event_hash, resulting_status
                FROM geolink_workforce_lifecycle_events WHERE event_id=:event_id
            """), {"event_id": event_id}).mappings().first()
            if existing is not None:
                # Exact event replay is idempotent; event IDs cannot be repurposed.
                if (existing["proposal_id"] != proposal_id or existing["action"] != action
                        or existing["actor_id"] != actor_id or existing["receipt_id"] != receipt_id
                        or existing["receipt_hash"] != receipt_hash
                        or existing["details_json"] != details_json):
                    raise WorkforceLifecycleError("event_id already exists with different content")
                return {"event_id": event_id, "status": existing["resulting_status"],
                        "event_hash": existing["event_hash"], "stored": True, "replayed": True}
            conn.execute(text("""
                INSERT INTO geolink_workforce_lifecycle_heads
                    (proposal_id,status,last_sequence,last_hash)
                VALUES (:proposal_id,'proposed',0,:zero_hash)
                ON CONFLICT(proposal_id) DO NOTHING
            """), {"proposal_id": proposal_id, "zero_hash": "0" * 64})
            lock_suffix = " FOR UPDATE" if self.engine.dialect.name == "postgresql" else ""
            head = conn.execute(text("""
                SELECT status,last_sequence,last_hash
                FROM geolink_workforce_lifecycle_heads
                WHERE proposal_id=:proposal_id
            """ + lock_suffix), {"proposal_id": proposal_id}).mappings().one()
            if action not in _TRANSITIONS.get(head["status"], set()):
                raise WorkforceLifecycleError(
                    f"transition {head['status']} -> {_ALLOWED_ACTIONS[action]} is not allowed"
                )
            if action == "approve_staging":
                required_gates = (
                    "evaluation_passed", "security_review_passed", "license_verified",
                    "sandbox_tests_passed",
                )
                failed_gates = [
                    gate for gate in required_gates
                    if normalized_details.get(gate) is not True
                ]
                if failed_gates:
                    raise WorkforceLifecycleError(
                        "staging approval requires all gates: " + ", ".join(failed_gates)
                    )
                if self.staging_evidence_verifier is None:
                    raise WorkforceLifecycleError(
                        "independent staging evidence verifier is not configured"
                    )
                try:
                    evidence_verified = self.staging_evidence_verifier(normalized_details)
                except Exception as exc:
                    raise WorkforceLifecycleError(
                        "staging evidence verification failed closed"
                    ) from exc
                if evidence_verified is not True:
                    raise WorkforceLifecycleError(
                        "staging evidence was not independently verified"
                    )
            sequence = int(head["last_sequence"]) + 1
            resulting_status = _ALLOWED_ACTIONS[action]
            created_at = datetime.now(timezone.utc).replace(tzinfo=None)
            body = {
                "event_id": event_id, "proposal_id": proposal_id, "sequence": sequence,
                "action": action, "resulting_status": resulting_status,
                "actor_id": actor_id, "receipt_id": receipt_id, "receipt_hash": receipt_hash,
                "previous_hash": head["last_hash"], "details_json": details_json,
                "created_at": created_at.isoformat(),
            }
            event_hash = sha256(self._canonical(body).encode("utf-8")).hexdigest()
            conn.execute(text("""
                INSERT INTO geolink_workforce_lifecycle_events
                (event_id,proposal_id,sequence,action,resulting_status,actor_id,receipt_id,
                 receipt_hash,previous_hash,event_hash,details_json,created_at)
                VALUES (:event_id,:proposal_id,:sequence,:action,:resulting_status,:actor_id,
                 :receipt_id,:receipt_hash,:previous_hash,:event_hash,:details_json,:created_at)
            """), {**body, "details_json": details_json, "event_hash": event_hash,
                   "created_at": created_at})
            conn.execute(text("""
                UPDATE geolink_workforce_lifecycle_heads
                SET status=:status,last_sequence=:sequence,last_hash=:event_hash
                WHERE proposal_id=:proposal_id
            """), {"status": resulting_status, "sequence": sequence,
                   "event_hash": event_hash, "proposal_id": proposal_id})
        return {
            "event_id": event_id, "proposal_id": proposal_id, "sequence": sequence,
            "status": resulting_status, "event_hash": event_hash, "stored": True,
            "activation_performed": False, "replayed": False,
        }


    def verify_chain(self, proposal_id: str) -> dict[str, Any]:
        """Verify the complete bounded chain and its authoritative head record.

        Never report a truncated prefix as a valid complete chain. Chains longer
        than the verification safety bound fail closed until a paginated verifier
        is used; the stored head is checked so head-row tampering is also detected.
        """
        if not isinstance(proposal_id, str) or not proposal_id.strip() or len(proposal_id) > 160:
            raise WorkforceLifecycleError("invalid proposal_id")
        with self.engine.connect() as conn:
            total_events = int(conn.execute(text("""
                SELECT COUNT(*) FROM geolink_workforce_lifecycle_events
                WHERE proposal_id=:proposal_id
            """), {"proposal_id": proposal_id}).scalar_one())
            head = conn.execute(text("""
                SELECT status,last_sequence,last_hash
                FROM geolink_workforce_lifecycle_heads
                WHERE proposal_id=:proposal_id
            """), {"proposal_id": proposal_id}).mappings().first()
        if total_events > 500:
            return {
                "valid": False, "complete": False,
                "reason": "verification_limit_exceeded",
                "verified_events": 0, "total_events": total_events,
            }
        events = self.list_events(proposal_id, limit=500)
        if len(events) != total_events:
            return {
                "valid": False, "complete": False,
                "reason": "event_count_changed_during_verification",
                "verified_events": 0, "total_events": total_events,
            }
        previous_hash = "0" * 64
        for expected_sequence, event in enumerate(events, start=1):
            if event["sequence"] != expected_sequence or event["previous_hash"] != previous_hash:
                return {
                    "valid": False, "complete": True,
                    "reason": "event_sequence_or_link_mismatch",
                    "verified_events": expected_sequence - 1,
                    "total_events": total_events,
                }
            body = {
                "event_id": event["event_id"], "proposal_id": event["proposal_id"],
                "sequence": event["sequence"], "action": event["action"],
                "resulting_status": event["resulting_status"], "actor_id": event["actor_id"],
                "receipt_id": event["receipt_id"], "receipt_hash": event["receipt_hash"],
                "previous_hash": event["previous_hash"],
                "details_json": self._canonical(event["details"]),
                "created_at": event["created_at"],
            }
            digest = sha256(self._canonical(body).encode("utf-8")).hexdigest()
            if digest != event["event_hash"]:
                return {
                    "valid": False, "complete": True,
                    "reason": "event_hash_mismatch",
                    "verified_events": expected_sequence - 1,
                    "total_events": total_events,
                }
            previous_hash = digest
        if head is None:
            if total_events:
                return {
                    "valid": False, "complete": True, "reason": "lifecycle_head_missing",
                    "verified_events": total_events, "total_events": total_events,
                }
            return {
                "valid": True, "complete": True, "verified_events": 0,
                "total_events": 0, "last_hash": previous_hash, "status": "proposed",
            }
        expected_status = events[-1]["resulting_status"] if events else "proposed"
        if (int(head["last_sequence"]) != total_events
                or head["last_hash"] != previous_hash
                or head["status"] != expected_status):
            return {
                "valid": False, "complete": True, "reason": "lifecycle_head_mismatch",
                "verified_events": total_events, "total_events": total_events,
            }
        return {
            "valid": True, "complete": True, "verified_events": total_events,
            "total_events": total_events, "last_hash": previous_hash,
            "status": expected_status,
        }

    def list_events(self, proposal_id: str, limit: int = 100) -> list[dict[str, Any]]:
        if not isinstance(proposal_id, str) or not proposal_id.strip() or len(proposal_id) > 160:
            raise WorkforceLifecycleError("invalid proposal_id")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise WorkforceLifecycleError("limit must be between 1 and 500")
        with self.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT event_id,proposal_id,sequence,action,resulting_status,actor_id,
                       receipt_id,receipt_hash,previous_hash,event_hash,details_json,created_at
                FROM geolink_workforce_lifecycle_events
                WHERE proposal_id=:proposal_id ORDER BY sequence ASC LIMIT :limit
            """), {"proposal_id": proposal_id, "limit": limit}).mappings().all()
        return [{
            **{key: row[key] for key in (
                "event_id","proposal_id","sequence","action","resulting_status","actor_id",
                "receipt_id","receipt_hash","previous_hash","event_hash"
            )},
            "details": json.loads(row["details_json"]),
            "created_at": (
                row["created_at"].isoformat()
                if hasattr(row["created_at"], "isoformat")
                else str(row["created_at"])
            ),
        } for row in rows]
