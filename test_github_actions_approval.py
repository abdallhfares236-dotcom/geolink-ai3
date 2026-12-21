import pytest

from github_actions_approval import GitHubActionsApprovalVerifier


def valid_environment(**overrides):
    values = {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW": "GeoLink Workforce Approval",
        "GITHUB_RUN_ID": "123456789",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_ACTOR": "repo-admin",
        "GEOLINK_GITHUB_TRIGGERING_ACTOR": "repo-admin",
        "GITHUB_REPOSITORY": "abdallhfares236-dotcom/geolink-ai3",
        "GEOLINK_WORKFORCE_APPROVER_ALLOWLIST": "repo-admin",
    }
    values.update(overrides)
    return values


def test_github_dispatch_receipt_is_bound_to_authenticated_runner_context():
    verifier = GitHubActionsApprovalVerifier(
        expected_repository="abdallhfares236-dotcom/geolink-ai3",
        environ=valid_environment(),
    )
    receipt = verifier.receipt_for("staff-runtime-01", "approve_staging")
    identity = verifier(receipt, "staff-runtime-01", "approve_staging")
    assert identity is not None
    assert identity["actor_id"] == "github:repo-admin"
    assert identity["receipt_id"].startswith("gha-")


@pytest.mark.parametrize("changes", [
    {"GITHUB_EVENT_NAME": "push"},
    {"GITHUB_REF": "refs/heads/feature/untrusted"},
    {"GITHUB_RUN_ATTEMPT": "2"},
    {"GITHUB_ACTOR": "contributor", "GEOLINK_GITHUB_TRIGGERING_ACTOR": "contributor"},
    {"GEOLINK_GITHUB_TRIGGERING_ACTOR": "different-user"},
    {"GITHUB_REPOSITORY": "attacker/other-repo"},
    {"GITHUB_WORKFLOW": "Unrelated workflow"},
])
def test_untrusted_or_replayed_github_context_fails_closed(changes):
    verifier = GitHubActionsApprovalVerifier(
        expected_repository="abdallhfares236-dotcom/geolink-ai3",
        environ=valid_environment(**changes),
    )
    with pytest.raises(PermissionError):
        verifier.receipt_for("staff-runtime-01", "approve_staging")


def test_receipt_cannot_be_reused_for_another_proposal_or_action():
    verifier = GitHubActionsApprovalVerifier(
        expected_repository="abdallhfares236-dotcom/geolink-ai3",
        environ=valid_environment(),
    )
    receipt = verifier.receipt_for("staff-runtime-01", "approve_staging")
    assert verifier(receipt, "staff-other-02", "approve_staging") is None
    assert verifier(receipt, "staff-runtime-01", "reject") is None
    tampered = {**receipt, "actor": "attacker"}
    assert verifier(tampered, "staff-runtime-01", "approve_staging") is None


def test_missing_allowlist_and_invalid_repository_fail_closed():
    verifier = GitHubActionsApprovalVerifier(
        expected_repository="abdallhfares236-dotcom/geolink-ai3",
        environ=valid_environment(GEOLINK_WORKFORCE_APPROVER_ALLOWLIST=""),
    )
    assert verifier(
        {"actor": "repo-admin"}, "staff-runtime-01", "approve_staging"
    ) is None
    with pytest.raises(ValueError):
        GitHubActionsApprovalVerifier(expected_repository="not-a-repository", environ={})


def test_allowlist_is_case_insensitive_but_actor_is_taken_from_github_context():
    verifier = GitHubActionsApprovalVerifier(
        expected_repository="abdallhfares236-dotcom/geolink-ai3",
        environ=valid_environment(GEOLINK_WORKFORCE_APPROVER_ALLOWLIST="REPO-ADMIN"),
    )
    receipt = verifier.receipt_for("staff-runtime-01", "reject")
    assert verifier(receipt, "staff-runtime-01", "reject")["actor_id"] == "github:repo-admin"
