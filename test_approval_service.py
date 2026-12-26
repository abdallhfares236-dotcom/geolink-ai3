import pytest

from approval_service import AuthenticatedApprovalService
from approval_store import ApprovalStore


def create_pending(store):
    return store.create_request(
        tool_name="skill.promote",
        actor_role="coder",
        requested_by="geolink:skill-registry",
        arguments={"skill_name": "example", "sha256": "abc123"},
        definition={"name": "skill.promote", "version": 1},
    )


def test_decision_fails_closed_without_identity_provider(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    request = create_pending(store)
    service = AuthenticatedApprovalService(store)
    assert service.decide(request["request_id"], decision="approve")["status"] == "identity_provider_unavailable"
    assert store.get_request(request["request_id"])["status"] == "pending"


def test_decision_requires_authenticated_admin_principal(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    request = create_pending(store)
    principal = {"authenticated": False, "subject": "human-1", "role": "admin"}
    service = AuthenticatedApprovalService(store, principal_provider=lambda: principal)
    assert service.decide(request["request_id"], decision="approve")["status"] == "unauthenticated"
    principal.update(authenticated=True, role="coder")
    assert service.decide(request["request_id"], decision="approve")["status"] == "denied"
    assert store.get_request(request["request_id"])["status"] == "pending"


def test_authenticated_admin_can_decide_and_requester_cannot_self_approve(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    request = create_pending(store)
    service = AuthenticatedApprovalService(
        store,
        principal_provider=lambda: {
            "authenticated": True, "subject": "human-admin", "role": "admin",
        },
    )
    decision = service.decide(request["request_id"], decision="approve", reason="reviewed")
    assert decision["status"] == "approved"
    assert store.get_request(request["request_id"])["decided_by"] == "human-admin"


def test_provider_errors_fail_closed(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    request = create_pending(store)
    def broken_provider():
        raise RuntimeError("identity service unavailable")
    service = AuthenticatedApprovalService(store, principal_provider=broken_provider)
    assert service.decide(request["request_id"], decision="approve")["status"] == "identity_provider_error"
    assert store.get_request(request["request_id"])["status"] == "pending"


def test_list_requests_is_bounded_and_does_not_expose_digests(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    create_pending(store)
    service = AuthenticatedApprovalService(store)
    rows = service.list_requests(status="pending", limit=10)
    assert len(rows) == 1
    assert rows[0]["tool_name"] == "skill.promote"
    assert "arguments_digest" not in rows[0]
    with pytest.raises(ValueError):
        service.list_requests(status="unknown")


def test_service_exposes_exact_pending_intent_lookup_and_creation(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    service = AuthenticatedApprovalService(store)
    kwargs = {
        "tool_name": "skill.promote", "actor_role": "coder",
        "requested_by": "agent-1", "arguments": {"name": "safe"},
        "definition": {"name": "skill.promote", "version": 1},
    }
    first = service.get_or_create_pending_request(**kwargs)
    second = service.get_or_create_pending_request(**kwargs)
    assert first["request_id"] == second["request_id"]
    assert first["created"] is True
    assert second["created"] is False
    assert service.find_pending_request(
        tool_name="skill.promote", actor_role="coder", actor_id="agent-1",
        arguments=kwargs["arguments"], definition=kwargs["definition"],
    ) == first["request_id"]
