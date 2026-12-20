import pytest

from provider_approval_admin import grant_task_approval, revoke_task_approval


class FakeQueue:
    def __init__(self, job):
        self.job = job

    def get_by_task_id(self, task_id):
        if self.job is None:
            return None
        return self.job if self.job["payload"]["task_request"]["task_id"] == task_id else None


class FakeApprovalStore:
    def __init__(self):
        self.grants = []
        self.revokes = []

    def grant(self, **kwargs):
        self.grants.append(kwargs)
        return {
            "status": "approved",
            "approval_id": kwargs["approval_id"],
            "task_id": kwargs["task_id"],
            "allowed_providers": list(kwargs["allowed_providers"]),
            "allowed_models": list(kwargs["allowed_models"]),
            "expires_at": 1234567890,
        }

    def revoke(self, approval_id, *, revoked_by, reason=""):
        self.revokes.append((approval_id, revoked_by, reason))
        return True


def _job(task_id="goal-1-step-01", status="queued", provider=None, model=None):
    return {
        "status": status,
        "payload": {
            "task_request": {
                "task_id": task_id,
                "preferred_provider": provider,
                "model_name": model,
            }
        },
    }


def test_grant_approval_is_bound_to_existing_queued_task_and_one_free_model():
    store = FakeApprovalStore()
    record = grant_task_approval(
        FakeQueue(_job()), store,
        task_id="goal-1-step-01",
        model_name="openai/gpt-oss-20b:free",
        approved_by="repo-maintainer",
        ttl_seconds=3600,
        reason="reviewed free model task",
    )
    grant = store.grants[0]
    assert record["status"] == "approved"
    assert grant["approved_by"] == "github-repo-maintainer"
    assert grant["allowed_providers"] == ("openrouter",)
    assert grant["allowed_models"] == ("openai/gpt-oss-20b:free",)
    assert grant["allow_paid_calls"] is False
    assert grant["allow_free_calls"] is True


def test_grant_refuses_missing_or_non_queued_task():
    store = FakeApprovalStore()
    with pytest.raises(ValueError, match="does not match"):
        grant_task_approval(
            FakeQueue(None), store, task_id="missing-task",
            model_name="openai/gpt-oss-20b:free", approved_by="maintainer",
        )
    with pytest.raises(ValueError, match="only queued"):
        grant_task_approval(
            FakeQueue(_job(status="running")), store, task_id="goal-1-step-01",
            model_name="openai/gpt-oss-20b:free", approved_by="maintainer",
        )


def test_grant_refuses_provider_or_model_mismatch():
    store = FakeApprovalStore()
    with pytest.raises(ValueError, match="different provider"):
        grant_task_approval(
            FakeQueue(_job(provider="gemini")), store, task_id="goal-1-step-01",
            model_name="openai/gpt-oss-20b:free", approved_by="maintainer",
        )
    with pytest.raises(ValueError, match="does not match"):
        grant_task_approval(
            FakeQueue(_job(model="openai/gpt-4o:free")), store, task_id="goal-1-step-01",
            model_name="openai/gpt-oss-20b:free", approved_by="maintainer",
        )


def test_revoke_uses_authenticated_actor():
    store = FakeApprovalStore()
    assert revoke_task_approval(
        store, approval_id="gh-approval-1", revoked_by="repo-maintainer", reason="no longer needed"
    )
    assert store.revokes == [("gh-approval-1", "github-repo-maintainer", "no longer needed")]
