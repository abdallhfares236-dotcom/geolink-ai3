from __future__ import annotations

import pytest

from portable_skill_approval_admin import (
    decide_portable_skill_approval,
    list_portable_skill_approvals,
    trusted_admin_principal,
)

BASE = {
    "GITHUB_EVENT_NAME": "workflow_dispatch",
    "GITHUB_REF": "refs/heads/main",
    "GITHUB_REPOSITORY": "abdallhfares236-dotcom/geolink-ai3",
    "GITHUB_RUN_ATTEMPT": "1",
    "GITHUB_ACTOR": "approved-admin",
    "GEOLINK_GITHUB_TRIGGERING_ACTOR": "approved-admin",
    "GEOLINK_PORTABLE_SKILL_APPROVER_ALLOWLIST": "approved-admin,other-admin",
}


def test_trusted_admin_is_derived_from_runner_context():
    assert trusted_admin_principal(BASE) == {
        "authenticated": True, "subject": "github:approved-admin", "role": "admin"
    }


@pytest.mark.parametrize("change", [
    {"GITHUB_EVENT_NAME": "push"},
    {"GITHUB_REF": "refs/heads/feature"},
    {"GITHUB_RUN_ATTEMPT": "2"},
    {"GITHUB_ACTOR": "unlisted"},
    {"GEOLINK_GITHUB_TRIGGERING_ACTOR": "different-user"},
    {"GITHUB_REPOSITORY": "attacker/other"},
])
def test_untrusted_context_fails_closed(change):
    env = {**BASE, **change}
    with pytest.raises(PermissionError):
        trusted_admin_principal(env)


def test_allowlist_must_be_configured():
    env = {**BASE, "GEOLINK_PORTABLE_SKILL_APPROVER_ALLOWLIST": ""}
    with pytest.raises(PermissionError):
        trusted_admin_principal(env)


class FakeStore:
    def __init__(self):
        self.rows = [
            {"request_id": "skill-1", "tool_name": "skill.portable.activate",
             "actor_role": "admin", "requested_by": "worker", "status": "pending",
             "requested_at": 1, "expires_at": 2, "arguments_digest": "secret"},
            {"request_id": "other-1", "tool_name": "provider.call",
             "actor_role": "admin", "requested_by": "worker", "status": "pending"},
        ]

    def list_requests(self, *, status, limit):
        return self.rows[:limit]

    def get_request(self, request_id):
        return next((row for row in self.rows if row["request_id"] == request_id), None)


def test_inbox_filters_tool_type_and_never_exposes_digests():
    rows = list_portable_skill_approvals(FakeStore(), limit=10)
    assert len(rows) == 1
    assert rows[0]["request_id"] == "skill-1"
    assert "arguments_digest" not in rows[0]


def test_inbox_limit_is_bounded():
    with pytest.raises(ValueError):
        list_portable_skill_approvals(FakeStore(), limit=101)


def test_decision_only_targets_portable_skill_approval():
    class Service:
        def __init__(self):
            self.store = FakeStore()
            self.decided = []

        def decide(self, request_id, *, decision, reason=""):
            self.decided.append((request_id, decision, reason))
            return {"ok": True, "status": "approved"}

    service = Service()
    assert decide_portable_skill_approval(
        service, "skill-1", decision="approve", reason="reviewed"
    )["status"] == "approved"
    assert decide_portable_skill_approval(
        service, "other-1", decision="approve"
    )["status"] == "not_found"
    assert service.decided == [("skill-1", "approve", "reviewed")]


def test_skill_inbox_scans_past_unrelated_approval_types():
    store = FakeStore()
    store.rows = [
        {"request_id": f"provider-{index}", "tool_name": "provider.call"}
        for index in range(25)
    ] + [store.rows[0]]
    rows = list_portable_skill_approvals(store, limit=10)
    assert [row["request_id"] for row in rows] == ["skill-1"]
