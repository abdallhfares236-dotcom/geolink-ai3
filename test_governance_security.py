import pytest

from governance import GovernanceManager


def test_unknown_roles_fail_closed_instead_of_inheriting_general(tmp_path):
    manager = GovernanceManager(str(tmp_path / "governance"))
    assert manager.has_permission("unrecognized-role", "execute_safe") is False
    assert manager.has_permission("", "execute_safe") is False
    assert manager.has_permission(None, "execute_safe") is False
    assert manager.has_permission("general", "execute_safe") is True


def test_agent_role_label_cannot_grant_sensitive_approval(tmp_path):
    manager = GovernanceManager(str(tmp_path / "governance"))
    assert manager.has_permission("admin", "approve_sensitive") is False
    assert manager.has_permission("general", "approve_sensitive") is False


def test_approval_resolution_fails_closed_without_authenticated_authorizer(tmp_path):
    manager = GovernanceManager(str(tmp_path / "governance"))
    request = manager.request_human_approval(
        action="promote_skill", target="example",
        requested_by_role="coder", reason="test",
    )
    with pytest.raises(PermissionError):
        manager.resolve_approval(
            request["id"], approved=True, decided_by="human_operator",
            approver_role="admin",
        )
    assert manager.list_approvals(status="pending")[0]["id"] == request["id"]


def test_approval_resolution_uses_trusted_authorizer_callback(tmp_path):
    manager = GovernanceManager(
        str(tmp_path / "governance"),
        approval_authorizer=lambda identity, role: identity == "human-42" and role == "admin",
    )
    request = manager.request_human_approval(
        action="promote_skill", target="example",
        requested_by_role="coder", reason="test", requested_by_identity="agent-1",
    )
    with pytest.raises(PermissionError):
        manager.resolve_approval(
            request["id"], approved=True, decided_by="fake-user",
            approver_role="admin",
        )
    resolved = manager.resolve_approval(
        request["id"], approved=True, decided_by="human-42",
        approver_role="admin",
    )
    assert resolved["status"] == "approved"


def test_approval_resolution_rejects_non_boolean_decisions(tmp_path):
    manager = GovernanceManager(
        str(tmp_path / "governance"),
        approval_authorizer=lambda identity, role: True,
    )
    request = manager.request_human_approval(
        action="modify_skill", target="example",
        requested_by_role="coder", reason="test",
    )
    with pytest.raises(ValueError):
        manager.resolve_approval(
            request["id"], approved="yes", decided_by="human-42",
            approver_role="admin",
        )


def test_approval_resolution_rejects_self_approval_and_replay(tmp_path):
    manager = GovernanceManager(
        str(tmp_path / "governance"),
        approval_authorizer=lambda identity, role: True,
    )
    request = manager.request_human_approval(
        action="promote_skill", target="example",
        requested_by_role="coder", reason="test",
        requested_by_identity="human-42",
    )
    with pytest.raises(PermissionError, match="self-approval"):
        manager.resolve_approval(
            request["id"], approved=True, decided_by="human-42",
            approver_role="admin",
        )
    manager.request_human_approval(
        action="promote_skill", target="example",
        requested_by_role="coder", reason="test",
        requested_by_identity="agent-1",
    )
    resolved = manager.resolve_approval(
        manager.list_approvals(status="pending")[0]["id"], approved=True,
        decided_by="human-42", approver_role="admin",
    )
    assert resolved["status"] == "approved"
    assert manager.resolve_approval(
        resolved["id"], approved=False, decided_by="human-42",
        approver_role="admin",
    ) is None
