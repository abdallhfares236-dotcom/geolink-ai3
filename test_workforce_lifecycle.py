import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, inspect, text

from executive_management_store import ExecutiveManagementStore
from workforce_lifecycle import WorkforceLifecycleError, WorkforceLifecycleStore


@pytest.fixture
def engine():
    value = create_engine("sqlite+pysqlite:///:memory:", future=True)
    ExecutiveManagementStore(value, initialize_schema=True)
    WorkforceLifecycleStore(value, initialize_schema=True)
    yield value
    value.dispose()


def proposal(engine, proposal_id="staff-storage-01"):
    ExecutiveManagementStore(engine).record_workforce_proposal(proposal_id, {
        "proposal_id": proposal_id, "status": "proposed",
        "requires_human_approval": True, "activation_performed": False,
    })
    return proposal_id


def trusted_verifier(receipt, proposal_id, action):
    if receipt != {"signature": "valid-test-signature"}:
        return None
    return {"actor_id": "verified-reviewer-42", "receipt_id": f"receipt-{proposal_id}-{action}"}


def verified_staging_evidence(details):
    evidence = details.get("evidence_bundle")
    if not isinstance(evidence, dict):
        return False
    required = (
        "evaluation_report_sha256", "security_review_sha256",
        "license_scan_sha256", "sandbox_run_sha256",
    )
    import re
    return all(
        isinstance(evidence.get(key), str)
        and re.fullmatch(r"[0-9a-f]{64}", evidence[key]) is not None
        for key in required
    )


def staging_details(**overrides):
    details = {
        "evaluation_passed": True,
        "security_review_passed": True,
        "license_verified": True,
        "sandbox_tests_passed": True,
        "evidence_bundle": {
            "evaluation_report_sha256": "a" * 64,
            "security_review_sha256": "b" * 64,
            "license_scan_sha256": "c" * 64,
            "sandbox_run_sha256": "d" * 64,
        },
    }
    details.update(overrides)
    return details


def test_lifecycle_requires_trusted_verifier_and_never_trusts_actor_input(engine):
    pid = proposal(engine)
    store = WorkforceLifecycleStore(engine)
    with pytest.raises(WorkforceLifecycleError, match="verifier is not configured"):
        store.record_decision(
            proposal_id=pid, event_id="event-1", action="approve_staging",
            approval_receipt={"actor_id": "admin", "approved": True},
        )


def test_lifecycle_records_authenticated_approval_as_staging_only(engine):
    pid = proposal(engine)
    store = WorkforceLifecycleStore(
        engine, trusted_verifier, staging_evidence_verifier=verified_staging_evidence
    )
    result = store.record_decision(
        proposal_id=pid, event_id="event-approve", action="approve_staging",
        approval_receipt={"signature": "valid-test-signature"},
        details=staging_details(),
    )
    assert result["status"] == "staging_approved"
    assert result["activation_performed"] is False
    event = store.list_events(pid)[0]
    assert event["actor_id"] == "verified-reviewer-42"
    assert event["sequence"] == 1


def test_lifecycle_rejects_invalid_receipt_and_unknown_proposal(engine):
    store = WorkforceLifecycleStore(engine, trusted_verifier)
    with pytest.raises(WorkforceLifecycleError, match="not authenticated"):
        store.record_decision(
            proposal_id="missing-proposal", event_id="event-1", action="reject",
            approval_receipt={"signature": "bad"},
        )
    pid = proposal(engine)
    with pytest.raises(WorkforceLifecycleError, match="not authenticated"):
        store.record_decision(
            proposal_id=pid, event_id="event-2", action="reject",
            approval_receipt={"signature": "bad"},
        )


def test_lifecycle_is_append_only_and_terminal_states_cannot_be_reopened(engine):
    pid = proposal(engine)
    store = WorkforceLifecycleStore(engine, trusted_verifier)
    store.record_decision(
        proposal_id=pid, event_id="event-reject", action="reject",
        approval_receipt={"signature": "valid-test-signature"},
    )
    with pytest.raises(WorkforceLifecycleError, match="not allowed"):
        store.record_decision(
            proposal_id=pid, event_id="event-reopen", action="approve_staging",
            approval_receipt={"signature": "valid-test-signature"},
            details={
                "evaluation_passed": True, "security_review_passed": True,
                "license_verified": True, "sandbox_tests_passed": True,
            },
        )
    events = store.list_events(pid)
    assert len(events) == 1
    assert events[0]["resulting_status"] == "rejected"


def test_lifecycle_event_chain_links_each_decision(engine):
    pid = proposal(engine)
    store = WorkforceLifecycleStore(engine, trusted_verifier)
    first = store.record_decision(
        proposal_id=pid, event_id="event-changes", action="request_changes",
        approval_receipt={"signature": "valid-test-signature"},
    )
    store = WorkforceLifecycleStore(
        engine, trusted_verifier, staging_evidence_verifier=verified_staging_evidence
    )
    second = store.record_decision(
        proposal_id=pid, event_id="event-stage", action="approve_staging",
        approval_receipt={"signature": "valid-test-signature"},
        details=staging_details(),
    )
    events = store.list_events(pid)
    assert len(events) == 2
    assert events[1]["previous_hash"] == first["event_hash"]
    assert events[1]["event_hash"] == second["event_hash"]


def test_lifecycle_replay_and_limit_are_bounded(engine):
    pid = proposal(engine)
    store = WorkforceLifecycleStore(engine, trusted_verifier)
    kwargs = dict(
        proposal_id=pid, event_id="event-replay", action="request_changes",
        approval_receipt={"signature": "valid-test-signature"},
    )
    first = store.record_decision(**kwargs)
    replay = store.record_decision(**kwargs)
    assert replay["replayed"] is True
    assert replay["event_hash"] == first["event_hash"]
    with pytest.raises(WorkforceLifecycleError):
        store.list_events(pid, limit=0)



def test_event_id_cannot_be_reused_for_a_different_decision(engine):
    pid = proposal(engine)
    store = WorkforceLifecycleStore(engine, trusted_verifier)
    store.record_decision(
        proposal_id=pid, event_id="same-event", action="request_changes",
        approval_receipt={"signature": "valid-test-signature"},
    )
    with pytest.raises(WorkforceLifecycleError, match="different content"):
        store.record_decision(
            proposal_id=pid, event_id="same-event", action="reject",
            approval_receipt={"signature": "valid-test-signature"},
        )


def test_hash_chain_verification_detects_tampering(engine):
    from sqlalchemy import text

    pid = proposal(engine)
    store = WorkforceLifecycleStore(engine, trusted_verifier)
    store.record_decision(
        proposal_id=pid, event_id="event-verified", action="request_changes",
        approval_receipt={"signature": "valid-test-signature"},
    )
    assert store.verify_chain(pid)["valid"] is True
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE geolink_workforce_lifecycle_events
            SET details_json=:details_json WHERE event_id=:event_id
        """), {"details_json": '{"tampered":true}', "event_id": "event-verified"})
    assert store.verify_chain(pid)["valid"] is False



def test_staging_approval_requires_every_quality_and_security_gate(engine):
    pid = proposal(engine)
    store = WorkforceLifecycleStore(
        engine, trusted_verifier, staging_evidence_verifier=verified_staging_evidence
    )
    with pytest.raises(WorkforceLifecycleError, match="sandbox_tests_passed"):
        store.record_decision(
            proposal_id=pid, event_id="event-incomplete-gates", action="approve_staging",
            approval_receipt={"signature": "valid-test-signature"},
            details=staging_details(sandbox_tests_passed=False),
        )
    result = store.record_decision(
        proposal_id=pid, event_id="event-all-gates", action="approve_staging",
        approval_receipt={"signature": "valid-test-signature"},
        details=staging_details(),
    )
    assert result["status"] == "staging_approved"
    assert result["activation_performed"] is False




def test_staging_approval_rejects_boolean_flags_without_independent_evidence_verifier(engine):
    pid = proposal(engine)
    store = WorkforceLifecycleStore(engine, trusted_verifier)
    with pytest.raises(WorkforceLifecycleError, match="independent staging evidence verifier"):
        store.record_decision(
            proposal_id=pid, event_id="event-unverified-evidence", action="approve_staging",
            approval_receipt={"signature": "valid-test-signature"},
            details=staging_details(),
        )


def test_staging_evidence_verifier_failure_fails_closed(engine):
    pid = proposal(engine)
    store = WorkforceLifecycleStore(
        engine, trusted_verifier, staging_evidence_verifier=lambda details: False
    )
    with pytest.raises(WorkforceLifecycleError, match="not independently verified"):
        store.record_decision(
            proposal_id=pid, event_id="event-failed-evidence", action="approve_staging",
            approval_receipt={"signature": "valid-test-signature"},
            details=staging_details(),
        )

def test_hash_chain_verification_detects_tampered_lifecycle_head(engine):
    from sqlalchemy import text

    pid = proposal(engine)
    store = WorkforceLifecycleStore(engine, trusted_verifier)
    store.record_decision(
        proposal_id=pid, event_id="event-head", action="request_changes",
        approval_receipt={"signature": "valid-test-signature"},
    )
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE geolink_workforce_lifecycle_heads
            SET last_hash=:bad_hash WHERE proposal_id=:proposal_id
        """), {"bad_hash": "f" * 64, "proposal_id": pid})
    result = store.verify_chain(pid)
    assert result["valid"] is False
    assert result["complete"] is True
    assert result["reason"] == "lifecycle_head_mismatch"


def test_hash_chain_verification_never_accepts_a_truncated_prefix(engine):
    from datetime import datetime
    from sqlalchemy import text

    pid = proposal(engine)
    store = WorkforceLifecycleStore(engine, trusted_verifier)
    rows = [{
        "event_id": f"bulk-event-{index}",
        "proposal_id": pid,
        "sequence": index,
        "action": "reject",
        "resulting_status": "rejected",
        "actor_id": "test-reviewer",
        "receipt_id": f"receipt-{index}",
        "receipt_hash": "0" * 64,
        "previous_hash": "0" * 64,
        "event_hash": "0" * 64,
        "details_json": "{}",
        "created_at": datetime.utcnow(),
    } for index in range(1, 502)]
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO geolink_workforce_lifecycle_events
            (event_id,proposal_id,sequence,action,resulting_status,actor_id,receipt_id,
             receipt_hash,previous_hash,event_hash,details_json,created_at)
            VALUES (:event_id,:proposal_id,:sequence,:action,:resulting_status,:actor_id,
             :receipt_id,:receipt_hash,:previous_hash,:event_hash,:details_json,:created_at)
        """), rows)
    result = store.verify_chain(pid)
    assert result["valid"] is False
    assert result["complete"] is False
    assert result["reason"] == "verification_limit_exceeded"
    assert result["total_events"] == 501


def test_lifecycle_constructor_does_not_create_audit_schema_implicitly():
    value = create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        WorkforceLifecycleStore(value)
        inspector = inspect(value)
        assert not inspector.has_table("geolink_workforce_lifecycle_heads")
        assert not inspector.has_table("geolink_workforce_lifecycle_events")
    finally:
        value.dispose()


@pytest.mark.skipif(
    not os.getenv("GEOLINK_TEST_POSTGRES_URL"),
    reason="PostgreSQL integration URL is not configured",
)
def test_explicit_postgres_migration_supports_executive_and_lifecycle_stores():
    database_url = os.environ["GEOLINK_TEST_POSTGRES_URL"]
    engine = create_engine(database_url, future=True)
    suffix = uuid4().hex[:12]
    proposal_id = "ci-workforce-" + suffix
    cycle_id = "ci-cycle-" + suffix
    try:
        migration = Path("migrations/20261223_executive_management.sql").read_text(
            encoding="utf-8"
        )
        statements = [
            item.strip() for item in migration.split(";")
            if item.strip() and item.strip().upper() not in {"BEGIN", "COMMIT"}
        ]
        with engine.begin() as connection:
            for statement in statements:
                connection.exec_driver_sql(statement)

        executive = ExecutiveManagementStore(engine)
        executive.record_cycle(cycle_id, {"directive": "migration integration"})
        executive.record_workforce_proposal(proposal_id, {
            "proposal_id": proposal_id,
            "status": "proposed",
            "requires_human_approval": True,
            "activation_performed": False,
        })
        lifecycle = WorkforceLifecycleStore(engine, trusted_verifier)
        result = lifecycle.record_decision(
            proposal_id=proposal_id,
            event_id="event-" + suffix,
            action="request_changes",
            approval_receipt={"signature": "valid-test-signature"},
            details={"reason": "CI migration integration"},
        )
        assert result["status"] == "changes_requested"
        assert result["sequence"] == 1
    finally:
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM geolink_workforce_lifecycle_events WHERE proposal_id=:id"),
                {"id": proposal_id},
            )
            connection.execute(
                text("DELETE FROM geolink_workforce_lifecycle_heads WHERE proposal_id=:id"),
                {"id": proposal_id},
            )
            connection.execute(
                text("DELETE FROM geolink_workforce_proposals WHERE proposal_id=:id"),
                {"id": proposal_id},
            )
            connection.execute(
                text("DELETE FROM geolink_executive_cycles WHERE cycle_id=:id"),
                {"id": cycle_id},
            )
        engine.dispose()


def test_lifecycle_hash_chain_detects_event_timestamp_tampering(engine):
    from sqlalchemy import text

    pid = proposal(engine, "staff-timestamp-01")
    store = WorkforceLifecycleStore(engine, trusted_verifier)
    store.record_decision(
        proposal_id=pid,
        event_id="event-timestamp-01",
        action="request_changes",
        approval_receipt={"signature": "valid-test-signature"},
        details={"reason": "initial review"},
    )
    assert store.verify_chain(pid)["valid"] is True
    with engine.begin() as connection:
        connection.execute(
            text("""
                UPDATE geolink_workforce_lifecycle_events
                SET created_at='2000-01-01 00:00:00'
                WHERE proposal_id=:proposal_id
            """),
            {"proposal_id": pid},
        )
    result = store.verify_chain(pid)
    assert result["valid"] is False
    assert result["reason"] == "event_hash_mismatch"
