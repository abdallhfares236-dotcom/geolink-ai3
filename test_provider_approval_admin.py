import pytest

from provider_approval_admin import grant_task_approval, list_pending_approvals, revoke_task_approval


class FakeQueue:
    def __init__(self, job):
        self.job = job

    def get_by_task_id(self, task_id):
        if self.job is None or isinstance(self.job, list):
            return None
        return self.job if self.job["payload"]["task_request"]["task_id"] == task_id else None

    def list_jobs(self, limit=100):
        if self.job is None:
            return []
        items = self.job if isinstance(self.job, list) else [self.job]
        return items[:limit]

    def promote_task_for_provider_approval(self, task_id, *, provider, model_name):
        assert provider == "openrouter"
        assert self.job["payload"]["task_request"]["task_id"] == task_id
        original_route = self.job["task_type"]
        approved_route = f"ai.task.approved.{provider}" + original_route[len("ai.task"):]
        self.job["task_type"] = approved_route
        self.job["payload"]["task_request"]["task_type"] = approved_route
        return self.job

    def revoke_task_for_provider_approval(self, task_id, *, provider="openrouter"):
        assert provider == "openrouter"
        if self.job is None or self.job["payload"]["task_request"]["task_id"] != task_id:
            return False
        prefix = f"ai.task.approved.{provider}"
        if self.job["status"] != "queued" or not self.job["task_type"].startswith(prefix):
            return False
        original_route = "ai.task" + self.job["task_type"][len(prefix):]
        self.job["task_type"] = original_route
        self.job["payload"]["task_request"]["task_type"] = original_route
        return True


class FakeApprovalStore:
    def __init__(self):
        self.grants = []
        self.revokes = []
        self.records = {}

    def grant(self, **kwargs):
        self.grants.append(kwargs)
        record = {
            "status": "approved",
            "approval_id": kwargs["approval_id"],
            "task_id": kwargs["task_id"],
            "allowed_providers": list(kwargs["allowed_providers"]),
            "allowed_models": list(kwargs["allowed_models"]),
            "expires_at": 1234567890,
        }
        self.records[record["approval_id"]] = record
        return record

    def get_by_approval_id(self, approval_id):
        return self.records.get(approval_id)

    def revoke(self, approval_id, *, revoked_by, reason=""):
        self.revokes.append((approval_id, revoked_by, reason))
        return approval_id in self.records


@pytest.fixture(autouse=True)
def _provider_approver_allowlist(monkeypatch):
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVER_ALLOWLIST", "repo-maintainer,maintainer")


def _job(task_id="goal-1-step-01", status="queued", provider=None, model=None):
    return {
        "status": status,
        "task_type": "ai.task",
        "payload": {
            "task_request": {
                "task_id": task_id,
                "task_type": "ai.task",
                "preferred_provider": provider,
                "model_name": model,
            }
        },
    }


def test_grant_approval_is_bound_to_existing_queued_task_and_promotes_exact_route():
    queue = FakeQueue(_job())
    store = FakeApprovalStore()
    record = grant_task_approval(
        queue, store,
        task_id="goal-1-step-01",
        model_name="openai/gpt-oss-20b:free",
        approved_by="repo-maintainer",
        ttl_seconds=3600,
        reason="reviewed free model task",
    )
    grant = store.grants[0]
    assert record["status"] == "approved"
    assert record["queue_task_type"] == "ai.task.approved.openrouter"
    assert grant["approved_by"] == "github-repo-maintainer"
    assert grant["allowed_providers"] == ("openrouter",)
    assert grant["allowed_models"] == ("openai/gpt-oss-20b:free",)
    assert grant["allow_paid_calls"] is False
    assert grant["allow_free_calls"] is True
    assert queue.job["task_type"] == "ai.task.approved.openrouter"
    assert queue.job["payload"]["task_request"]["task_type"] == "ai.task.approved.openrouter"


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


def test_revoke_uses_authenticated_actor_and_demotes_queued_task():
    queue = FakeQueue(_job())
    store = FakeApprovalStore()
    approval_id = "gh-approval-1"
    task_id = "goal-1-step-01"
    store.records[approval_id] = {"approval_id": approval_id, "task_id": task_id, "allowed_providers": ["openrouter"]}
    queue.promote_task_for_provider_approval(
        task_id, provider="openrouter", model_name="openai/gpt-oss-20b:free"
    )
    result = revoke_task_approval(
        queue, store, approval_id=approval_id, task_id=task_id,
        revoked_by="repo-maintainer", reason="no longer needed"
    )
    assert result == {
        "status": "revoked", "approval_id": approval_id,
        "task_id": task_id, "queue_demoted": True,
    }
    assert store.revokes == [(approval_id, "github-repo-maintainer", "no longer needed")]
    assert queue.job["task_type"] == "ai.task"


def test_revoke_refuses_approval_for_a_different_task():
    queue = FakeQueue(_job())
    store = FakeApprovalStore()
    store.records["gh-approval-2"] = {"approval_id": "gh-approval-2", "task_id": "other-task"}
    with pytest.raises(ValueError, match="does not belong"):
        revoke_task_approval(
            queue, store, approval_id="gh-approval-2", task_id="goal-1-step-01",
            revoked_by="repo-maintainer",
        )


def test_grant_approval_preserves_specialist_task_route():
    task_id = "goal-1-research"
    job = _job(task_id)
    job["task_type"] = "ai.task.research"
    job["payload"]["task_request"]["task_type"] = "ai.task.research"
    queue = FakeQueue(job)
    store = FakeApprovalStore()
    record = grant_task_approval(
        queue, store, task_id=task_id,
        model_name="openai/gpt-oss-20b:free",
        approved_by="repo-maintainer", ttl_seconds=3600,
        reason="approved research specialist",
    )
    assert record["queue_task_type"] == "ai.task.approved.openrouter.research"
    assert queue.job["payload"]["task_request"]["task_type"] == "ai.task.approved.openrouter.research"



def test_pending_approval_inbox_lists_only_queued_eligible_tasks_and_redacts_secrets():
    candidate = _job("goal-ready-task")
    candidate["created_at"] = 1735000000
    candidate["payload"]["task_request"].update({
        "objective": "Review source OPENAI_API_KEY=sk-topsecret API_KEY=topsecret and Authorization: Bearer abc.def.ghi",
        "preferred_provider": None,
        "model_name": None,
    })
    running = _job("goal-running-task", status="running")
    approved = _job("goal-approved-task")
    approved["task_type"] = "ai.task.approved.openrouter"
    approved["payload"]["task_request"]["task_type"] = "ai.task.approved.openrouter"
    gemini_candidate = _job("goal-gemini-task", provider="gemini")
    unsupported_provider = _job("goal-anthropic-task", provider="anthropic")
    wrong_model = _job("goal-paid-model-task", model="openai/gpt-4o")
    malformed = _job("goal-malformed-task")
    malformed["payload"]["task_request"]["task_type"] = "ai.task.research"

    result = list_pending_approvals(
        FakeQueue([candidate, running, approved, gemini_candidate, unsupported_provider, wrong_model, malformed]),
        limit=10,
    )

    assert result["status"] == "pending"
    assert result["count"] == 2
    assert result["scanned_records"] == 7
    assert result["has_more_candidates"] is False
    item = result["tasks"][0]
    assert item["task_id"] == "goal-ready-task"
    assert item["task_type"] == "ai.task"
    assert item["provider"] is None
    assert result["tasks"][1]["provider"] == "gemini"
    assert "topsecret" not in item["objective_preview"]
    assert "sk-topsecret" not in item["objective_preview"]
    assert "abc.def.ghi" not in item["objective_preview"]
    assert "[REDACTED]" in item["objective_preview"]


def test_pending_approval_inbox_enforces_bounded_limit():
    with pytest.raises(ValueError, match="between 1 and 100"):
        list_pending_approvals(FakeQueue([]), limit=0)
    with pytest.raises(ValueError, match="between 1 and 100"):
        list_pending_approvals(FakeQueue([]), limit=101)


def test_grant_rejects_non_allowlisted_actor_before_queue_or_store_mutation():
    queue = FakeQueue(_job())
    store = FakeApprovalStore()
    with pytest.raises(PermissionError, match="not an approved provider approver"):
        grant_task_approval(
            queue, store, task_id="goal-1-step-01",
            model_name="openai/gpt-oss-20b:free", approved_by="unlisted-user",
        )
    assert queue.job["task_type"] == "ai.task"
    assert store.grants == []


def test_revoke_rejects_non_allowlisted_actor_before_store_or_queue_mutation():
    queue = FakeQueue(_job())
    store = FakeApprovalStore()
    approval_id = "gh-approval-untrusted"
    store.records[approval_id] = {"approval_id": approval_id, "task_id": "goal-1-step-01"}
    with pytest.raises(PermissionError, match="not an approved provider approver"):
        revoke_task_approval(
            queue, store, approval_id=approval_id, task_id="goal-1-step-01",
            revoked_by="unlisted-user",
        )
    assert store.revokes == []
    assert queue.job["task_type"] == "ai.task"


def test_grant_fails_closed_when_approver_allowlist_is_missing(monkeypatch):
    monkeypatch.delenv("GEOLINK_PROVIDER_APPROVER_ALLOWLIST")
    queue = FakeQueue(_job())
    store = FakeApprovalStore()
    with pytest.raises(PermissionError, match="allowlist is not configured"):
        grant_task_approval(
            queue, store, task_id="goal-1-step-01",
            model_name="openai/gpt-oss-20b:free", approved_by="repo-maintainer",
        )
    assert queue.job["task_type"] == "ai.task"
    assert store.grants == []


def test_grant_gemini_free_approval_promotes_only_gemini_route():
    queue = FakeQueue(_job(provider="gemini"))
    store = FakeApprovalStore()
    record = grant_task_approval(
        queue, store, task_id="goal-1-step-01",
        model_name="gemini-4-hydrogen", provider="gemini",
        approved_by="repo-maintainer", ttl_seconds=3600,
        reason="approved free-tier Gemini task",
    )
    assert record["queue_task_type"] == "ai.task.approved.gemini"
    assert store.grants[0]["allowed_providers"] == ("gemini",)
    assert store.grants[0]["allowed_models"] == ("gemini-4-hydrogen",)
    assert queue.job["task_type"] == "ai.task.approved.gemini"


def test_gemini_approval_rejects_paid_or_unlisted_model():
    queue = FakeQueue(_job(provider="gemini"))
    store = FakeApprovalStore()
    with pytest.raises(ValueError, match="pinned free-only"):
        grant_task_approval(
            queue, store, task_id="goal-1-step-01",
            model_name="gemini-4-carbon", provider="gemini",
            approved_by="repo-maintainer",
        )
    assert queue.job["task_type"] == "ai.task"
    assert store.grants == []
