from __future__ import annotations

import hashlib
import json

from skill_effectiveness_review import request_skill_effectiveness_review, decide_skill_effectiveness_review
from skill_effectiveness_activation_gate import request_evaluation_gated_skill_activation


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()


class EvaluationStore:
    def __init__(self):
        self.evaluation = {
            "status": "candidate_improved",
            "benchmark_id": "benchmark-1",
            "candidate_revision": "rev-2",
            "candidate_fingerprint": hashlib.sha256(b"candidate-skill").hexdigest(),
            "automatic_promotion": False,
            "human_review_required": True,
            "verification_status": "trusted_signed_benchmark_loader",
        }
    def get(self, evaluation_id):
        return {"evaluation_id": evaluation_id, "evaluation": self.evaluation, "evaluation_sha256": digest(self.evaluation)}
    def list_recent(self, *, limit=100):
        return [self.get("eval-1")]


class ApprovalStore:
    def __init__(self):
        self.rows = {}
        self.counter = 0
    def create_request(self, **kwargs):
        self.counter += 1
        request_id = f"request-{self.counter}"
        self.rows[request_id] = {
            **kwargs, "request_id": request_id, "status": "pending",
            "arguments_digest": digest(kwargs["arguments"]),
            "definition_digest": digest(kwargs["definition"]),
            "requested_at": 1, "expires_at": 9999999999,
        }
        return {"request_id": request_id, "status": "pending"}
    def get_request(self, request_id):
        return self.rows.get(request_id)
    def list_requests(self, *, status, limit):
        return [r for r in self.rows.values() if r["status"] == status][:limit]


class ApprovalService:
    def __init__(self):
        self.store = ApprovalStore()
    def request(self, **kwargs):
        return self.store.create_request(**kwargs)
    def decide(self, request_id, *, decision, reason=""):
        self.store.rows[request_id]["status"] = "approved" if decision == "approve" else "rejected"
        return {"ok": True, "status": self.store.rows[request_id]["status"]}


class Lifecycle:
    def __init__(self):
        self.entries = [{
            "name": "safe-research", "status": "quarantined",
            "sha256": hashlib.sha256(b"candidate-skill").hexdigest(),
            "tool_permissions": [], "network_access": False, "code_execution": False,
        }]
        self.calls = []
    def list(self):
        return self.entries
    def request_activation(self, name, *, actor_role):
        self.calls.append((name, actor_role))
        return {"ok": True, "status": "pending", "request_id": "activation-1"}
    def activate(self, *args, **kwargs):
        raise AssertionError("activation must never be called by the gate")


def setup():
    evaluations, service, lifecycle = EvaluationStore(), ApprovalService(), Lifecycle()
    review = request_skill_effectiveness_review(evaluations, service, evaluation_id="eval-1")
    return evaluations, service, lifecycle, review


def test_gate_requires_approved_review_then_creates_separate_activation_request():
    evaluations, service, lifecycle, review = setup()
    result = request_evaluation_gated_skill_activation(
        evaluation_id="eval-1", review_request_id=review["request_id"],
        expected_candidate_revision="rev-2", evaluation_store=evaluations,
        review_store=service.store, portable_skill_lifecycle=lifecycle,
        skill_name="safe-research",
    )
    assert result["status"] == "human_review_not_approved"
    assert lifecycle.calls == []
    decide_skill_effectiveness_review(service, review["request_id"], decision="approve")
    result = request_evaluation_gated_skill_activation(
        evaluation_id="eval-1", review_request_id=review["request_id"],
        expected_candidate_revision="rev-2", evaluation_store=evaluations,
        review_store=service.store, portable_skill_lifecycle=lifecycle,
        skill_name="safe-research",
    )
    assert result["status"] == "separate_activation_review_pending"
    assert result["activation_request_id"] == "activation-1"
    assert result["activation_performed"] is False
    assert result["instruction_context_enabled"] is False
    assert result["worker_permissions_changed"] is False
    assert lifecycle.calls == [("safe-research", "admin")]


def test_gate_rejects_revision_mismatch_and_non_improved_evaluation():
    evaluations, service, lifecycle, review = setup()
    decide_skill_effectiveness_review(service, review["request_id"], decision="approve")
    args = dict(
        evaluation_id="eval-1", review_request_id=review["request_id"],
        expected_candidate_revision="wrong-revision", evaluation_store=evaluations,
        review_store=service.store, portable_skill_lifecycle=lifecycle,
        skill_name="safe-research",
    )
    assert request_evaluation_gated_skill_activation(**args)["status"] == "candidate_revision_mismatch"
    evaluations.evaluation["status"] = "candidate_regressed"
    row = evaluations.get("eval-1")
    assert request_evaluation_gated_skill_activation(**args)["status"] == "candidate_not_improved"
    assert lifecycle.calls == []


def test_gate_rejects_staged_skill_that_does_not_match_evaluated_fingerprint():
    evaluations, service, lifecycle, review = setup()
    decide_skill_effectiveness_review(service, review["request_id"], decision="approve")
    lifecycle.entries[0]["sha256"] = "f" * 64
    result = request_evaluation_gated_skill_activation(
        evaluation_id="eval-1", review_request_id=review["request_id"],
        expected_candidate_revision="rev-2", evaluation_store=evaluations,
        review_store=service.store, portable_skill_lifecycle=lifecycle,
        skill_name="safe-research",
    )
    assert result["status"] == "staged_skill_fingerprint_mismatch"
    assert lifecycle.calls == []


def test_gate_rejects_corrupt_evidence_and_non_quarantined_skill():
    evaluations, service, lifecycle, review = setup()
    decide_skill_effectiveness_review(service, review["request_id"], decision="approve")
    row = evaluations.get("eval-1")
    row["evaluation_sha256"] = "0" * 64
    evaluations.get = lambda _: row
    args = dict(
        evaluation_id="eval-1", review_request_id=review["request_id"],
        expected_candidate_revision="rev-2", evaluation_store=evaluations,
        review_store=service.store, portable_skill_lifecycle=lifecycle,
        skill_name="safe-research",
    )
    assert request_evaluation_gated_skill_activation(**args)["status"] == "evaluation_integrity_mismatch"
    assert lifecycle.calls == []
