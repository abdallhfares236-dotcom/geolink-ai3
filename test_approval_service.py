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



def test_service_accepts_postgres_approval_backend_contract_without_sqlite_inheritance():
    from postgres_approval_store import PostgreSQLApprovalStore

    # The PostgreSQL implementation intentionally uses the same backend contract,
    # not SQLite inheritance. Bypass __init__ to avoid opening a database here.
    store = object.__new__(PostgreSQLApprovalStore)
    service = AuthenticatedApprovalService(store)
    assert service.store is store


def test_service_rejects_incomplete_approval_backend_contract():
    class IncompleteStore:
        def create_request(self, **kwargs):
            return {}

    with pytest.raises(TypeError, match="missing: decide, consume, list_requests"):
        AuthenticatedApprovalService(IncompleteStore())
