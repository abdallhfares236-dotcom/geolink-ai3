from __future__ import annotations

import hashlib
import json
import pytest

from skill_effectiveness_review import (
    TOOL_NAME,
    decide_skill_effectiveness_review,
    list_skill_effectiveness_reviews,
    request_skill_effectiveness_review,
)


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


class FakeStore:
    def __init__(self):
        self.requests = {}
        self.rows = []
        self.counter = 0

    def create_request(self, **kwargs):
        self.counter += 1
        request_id = f"review-{self.counter}"
        row = {
            **kwargs,
            "request_id": request_id,
            "arguments_digest": digest(dict(kwargs["arguments"])),
            "definition_digest": digest(dict(kwargs["definition"])),
            "status": "pending",
            "requested_at": 1,
            "expires_at": 100,
        }
        self.requests[request_id] = row
        self.rows.append(row)
        return {"request_id": request_id, "status": "pending"}

    def get_request(self, request_id):
        return self.requests.get(request_id)

    def list_requests(self, *, status, limit):
        return [row for row in self.rows if row["status"] == status][:limit]

    def decide(self, request_id, *, decision, decided_by, decided_role, reason):
        row = self.requests[request_id]
        row["status"] = "approved" if decision == "approve" else "rejected"
        return {"ok": True, "status": row["status"]}


class FakeApprovalService:
    def __init__(self):
        self.store = FakeStore()
        self.decisions = []

    def request(self, **kwargs):
        return self.store.create_request(**kwargs)

    def decide(self, request_id, *, decision, reason=""):
        self.decisions.append((request_id, decision, reason))
        return self.store.decide(
            request_id, decision=decision, decided_by="github:reviewer",
            decided_role="admin", reason=reason,
        )


class FakeEvaluationStore:
    def __init__(self):
        self.evaluation = {
            "status": "candidate_improved",
            "benchmark_id": "coding-v1",
            "candidate_revision": "r2",
            "automatic_promotion": False,
            "human_review_required": True,
        }

    def get(self, evaluation_id):
        return {
            "evaluation_id": evaluation_id,
            "evaluation": self.evaluation,
            "evaluation_sha256": digest(self.evaluation),
        }

    def list_recent(self, *, limit=100):
        return [self.get("eval-2")]


def test_review_request_binds_immutable_evaluation_and_is_idempotent():
    evaluations, approvals = FakeEvaluationStore(), FakeApprovalService()
    first = request_skill_effectiveness_review(evaluations, approvals, evaluation_id="eval-1")
    second = request_skill_effectiveness_review(evaluations, approvals, evaluation_id="eval-1")
    assert first["status"] == "pending"
    assert first["reused"] is False
    assert second["request_id"] == first["request_id"]
    assert second["reused"] is True
    row = approvals.store.get_request(first["request_id"])
    assert row["tool_name"] == TOOL_NAME
    assert row["arguments_digest"] == digest({
        "evaluation_id": "eval-1",
        "evaluation_sha256": evaluations.get("eval-1")["evaluation_sha256"],
        "benchmark_id": "coding-v1",
        "candidate_revision": "r2",
        "evaluation_status": "candidate_improved",
    })


def test_review_inbox_filters_only_effectiveness_review_requests():
    approvals = FakeApprovalService()
    request_skill_effectiveness_review(FakeEvaluationStore(), approvals, evaluation_id="eval-2")
    approvals.store.rows.append({
        "request_id": "provider-1", "tool_name": "provider.call", "status": "pending"
    })
    rows = list_skill_effectiveness_reviews(approvals.store, FakeEvaluationStore())
    assert len(rows) == 1
    assert rows[0]["tool_name"] == TOOL_NAME
    assert rows[0]["evaluation_id"] == "eval-2"
    assert rows[0]["benchmark_id"] == "coding-v1"
    assert rows[0]["candidate_revision"] == "r2"
    assert rows[0]["evaluation_status"] == "candidate_improved"
    assert "arguments_digest" not in rows[0]


def test_review_decision_is_human_record_only_and_rejects_other_tools():
    approvals = FakeApprovalService()
    request = request_skill_effectiveness_review(FakeEvaluationStore(), approvals, evaluation_id="eval-3")
    result = decide_skill_effectiveness_review(
        approvals, request["request_id"], decision="approve", reason="evidence reviewed"
    )
    assert result["status"] == "approved"
    assert result["activation_performed"] is False
    assert result["worker_permissions_changed"] is False
    assert decide_skill_effectiveness_review(
        approvals, "unknown", decision="approve"
    )["status"] == "not_found"


def test_review_requires_persisted_non_promoting_human_review_record():
    class UnsafeEvaluationStore:
        def get(self, evaluation_id):
            unsafe_evaluation = {
                "automatic_promotion": True,
                "human_review_required": True,
            }
            return {
                "evaluation": unsafe_evaluation,
                "evaluation_sha256": digest(unsafe_evaluation),
            }

    with pytest.raises(PermissionError, match="non-promoting"):
        request_skill_effectiveness_review(
            UnsafeEvaluationStore(), FakeApprovalService(), evaluation_id="unsafe"
        )


def test_review_rejects_missing_persisted_record():
    class Missing:
        def get(self, evaluation_id):
            return None

    with pytest.raises(LookupError, match="not found"):
        request_skill_effectiveness_review(Missing(), FakeApprovalService(), evaluation_id="missing")


def test_review_inbox_fails_closed_when_evaluation_cannot_be_resolved():
    approvals = FakeApprovalService()
    request_skill_effectiveness_review(FakeEvaluationStore(), approvals, evaluation_id="eval-orphan")
    class EmptyEvaluationStore:
        def list_recent(self, *, limit=100):
            return []
    rows = list_skill_effectiveness_reviews(approvals.store, EmptyEvaluationStore())
    assert rows == []
