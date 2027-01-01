import pytest

import scripts.record_workforce_decision as decisions


PROPOSAL_ID = "staff-observed-queue-failed_tasks-42d19e06aee6"


class FakeEngine:
    def dispose(self):
        self.disposed = True


class FakeExecutiveStore:
    def __init__(self, engine):
        pass

    def get_workforce_proposal(self, proposal_id):
        return {"proposal": {
            "proposal_id": proposal_id,
            "requires_human_approval": True,
            "activation_performed": False,
        }}


class FakeApprovalVerifier:
    def __init__(self, **kwargs):
        pass

    def receipt_for(self, proposal_id, action):
        return {"proposal_id": proposal_id, "action": action, "human": True}


class FakeStagingVerifier:
    def __init__(self, *args, **kwargs):
        pass

    def approval_details(self, proposal_id):
        return {
            "evaluation_passed": True,
            "security_review_passed": True,
            "license_verified": True,
            "sandbox_tests_passed": True,
            "evidence_bundle": {
                "proposal_id": proposal_id,
                "run_id": "123456",
                "head_sha": "a" * 40,
                "workflow_path": ".github/workflows/workforce-staging-evidence.yml",
                "evidence_hashes": {
                    "evaluation": "a" * 64,
                    "security": "b" * 64,
                    "license": "c" * 64,
                    "sandbox": "d" * 64,
                },
            },
        }


class FakeEvaluationLedger:
    decision = {"eligible_for_review": True, "verified_samples": 12, "wilson_lower_bound": 0.78}

    def __init__(self, engine):
        pass

    def promotion_decision(self, worker_id):
        self.worker_id = worker_id
        return {**self.decision, "agent_id": worker_id}


class FakeLifecycleStore:
    called = False
    details = None

    def __init__(self, *args, **kwargs):
        pass

    def record_decision(self, **kwargs):
        type(self).called = True
        type(self).details = kwargs["details"]
        return {"status": "staging_approved"}


def _patch(monkeypatch):
    FakeEvaluationLedger.decision = {
        "eligible_for_review": True,
        "verified_samples": 12,
        "wilson_lower_bound": 0.78,
    }
    monkeypatch.setattr(decisions, "create_engine", lambda *args, **kwargs: FakeEngine())
    monkeypatch.setattr(decisions, "ExecutiveManagementStore", FakeExecutiveStore)
    monkeypatch.setattr(decisions, "GitHubActionsApprovalVerifier", FakeApprovalVerifier)
    monkeypatch.setattr(decisions, "PostgreSQLWorkforceStagingEvidenceVerifier", FakeStagingVerifier)
    monkeypatch.setattr(decisions, "PostgreSQLEvaluationLedger", FakeEvaluationLedger)
    monkeypatch.setattr(decisions, "WorkforceLifecycleStore", FakeLifecycleStore)
    FakeLifecycleStore.called = False
    FakeLifecycleStore.details = None


def test_human_staging_approval_requires_eligible_independently_verified_worker_samples(monkeypatch):
    _patch(monkeypatch)
    result = decisions.record_dispatch_decision(
        database_url="postgresql://user:pass@db.example/geolink",
        expected_repository="owner/repo",
        proposal_id=PROPOSAL_ID,
        action="approve_staging",
        reason="Staging checks passed",
        environ={"GITHUB_RUN_ID": "789", "GITHUB_SHA": "a" * 40, "ACTIONS_READ_TOKEN": "test-token"},
    )
    assert result["action"] == "approve_staging"
    assert FakeLifecycleStore.called
    assert FakeLifecycleStore.details["worker_id"].startswith("coordination_worker--")
    assert FakeLifecycleStore.details["evaluation_decision"]["eligible_for_review"] is True


def test_human_staging_approval_fails_closed_when_evaluation_samples_are_insufficient(monkeypatch):
    _patch(monkeypatch)
    FakeEvaluationLedger.decision = {
        "eligible_for_review": False,
        "verified_samples": 3,
        "wilson_lower_bound": 0.31,
    }
    with pytest.raises(ValueError, match="not eligible for human approval"):
        decisions.record_dispatch_decision(
            database_url="postgresql://user:pass@db.example/geolink",
            expected_repository="owner/repo",
            proposal_id=PROPOSAL_ID,
            action="approve_staging",
            reason="Staging checks passed",
            environ={"GITHUB_RUN_ID": "789", "ACTIONS_READ_TOKEN": "test-token"},
        )
    assert not FakeLifecycleStore.called
