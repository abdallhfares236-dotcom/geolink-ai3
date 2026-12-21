import pytest
from sqlalchemy import create_engine

from executive_management_store import ExecutiveManagementStore
from workforce_lifecycle import WorkforceLifecycleError, WorkforceLifecycleStore


@pytest.fixture
def engine():
    value = create_engine("sqlite+pysqlite:///:memory:", future=True)
    ExecutiveManagementStore(value)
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
    store = WorkforceLifecycleStore(engine, trusted_verifier)
    result = store.record_decision(
        proposal_id=pid, event_id="event-approve", action="approve_staging",
        approval_receipt={"signature": "valid-test-signature"},
        details={
            "evaluation_passed": True, "security_review_passed": True,
            "license_verified": True, "sandbox_tests_passed": True,
        },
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
    second = store.record_decision(
        proposal_id=pid, event_id="event-stage", action="approve_staging",
        approval_receipt={"signature": "valid-test-signature"},
        details={
            "evaluation_passed": True, "security_review_passed": True,
            "license_verified": True, "sandbox_tests_passed": True,
        },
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
            SET details_json=:details WHERE event_id=:event_id
        """), {"details": '{"tampered":true}', "event_id": "event-verified"})
    assert store.verify_chain(pid)["valid"] is False



def test_staging_approval_requires_every_quality_and_security_gate(engine):
    pid = proposal(engine)
    store = WorkforceLifecycleStore(engine, trusted_verifier)
    with pytest.raises(WorkforceLifecycleError, match="sandbox_tests_passed"):
        store.record_decision(
            proposal_id=pid, event_id="event-incomplete-gates", action="approve_staging",
            approval_receipt={"signature": "valid-test-signature"},
            details={
                "evaluation_passed": True, "security_review_passed": True,
                "license_verified": True,
            },
        )
    result = store.record_decision(
        proposal_id=pid, event_id="event-all-gates", action="approve_staging",
        approval_receipt={"signature": "valid-test-signature"},
        details={
            "evaluation_passed": True, "security_review_passed": True,
            "license_verified": True, "sandbox_tests_passed": True,
        },
    )
    assert result["status"] == "staging_approved"
    assert result["activation_performed"] is False
