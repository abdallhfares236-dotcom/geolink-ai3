"""Second-stage skill activation requests gated by an approved evidence review.

This module never activates a skill. It permits creation of the existing,
independent portable-skill approval request only after the exact persisted
evaluation has a matching, approved human-review record.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from skill_effectiveness_review import list_skill_effectiveness_reviews


def _digest(value: dict[str, Any]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def request_evaluation_gated_skill_activation(
    *,
    evaluation_id: str,
    review_request_id: str,
    expected_candidate_revision: str,
    evaluation_store: Any,
    review_store: Any,
    portable_skill_lifecycle: Any,
    skill_name: str,
) -> dict[str, Any]:
    """Create a separate activation approval request after approved evaluation review.

    Preconditions: immutable evaluation integrity, exact approved review request,
    candidate revision match, and a still-quarantined portable skill. The lifecycle
    then creates its own digest-bound human approval request; this function never
    calls activate(), consumes approval, loads instructions, or grants capabilities.
    """
    for value, label, maximum in (
        (evaluation_id, "evaluation_id", 200),
        (review_request_id, "review_request_id", 200),
        (expected_candidate_revision, "expected_candidate_revision", 200),
        (skill_name, "skill_name", 128),
    ):
        if not isinstance(value, str) or not value.strip() or len(value) > maximum:
            raise ValueError(f"{label} must be a non-empty bounded string")

    row = evaluation_store.get(evaluation_id.strip())
    if not isinstance(row, dict) or not isinstance(row.get("evaluation"), dict):
        return {"ok": False, "status": "evaluation_not_found"}
    evaluation = row["evaluation"]
    digest = row.get("evaluation_sha256")
    if not isinstance(digest, str) or digest != _digest(evaluation):
        return {"ok": False, "status": "evaluation_integrity_mismatch"}
    if evaluation.get("automatic_promotion") is not False:
        return {"ok": False, "status": "automatic_promotion_not_allowed"}
    if evaluation.get("human_review_required") is not True:
        return {"ok": False, "status": "human_review_not_required"}
    if evaluation.get("status") != "candidate_improved":
        return {"ok": False, "status": "candidate_not_improved"}
    if evaluation.get("candidate_revision") != expected_candidate_revision.strip():
        return {"ok": False, "status": "candidate_revision_mismatch"}
    if evaluation.get("verification_status") != "trusted_signed_benchmark_loader":
        return {"ok": False, "status": "evidence_not_verified"}

    review = review_store.get_request(review_request_id.strip())
    if not isinstance(review, dict):
        return {"ok": False, "status": "review_request_not_found"}
    if review.get("tool_name") != "skill.effectiveness.review":
        return {"ok": False, "status": "not_an_effectiveness_review"}
    if review.get("status") != "approved":
        return {"ok": False, "status": "human_review_not_approved"}

    inbox = list_skill_effectiveness_reviews(
        review_store, evaluation_store, status="approved", limit=100
    )
    matched = next(
        (item for item in inbox
         if item.get("request_id") == review_request_id.strip()
         and item.get("evaluation_id") == evaluation_id.strip()
         and item.get("evaluation_sha256") == digest
         and item.get("candidate_revision") == expected_candidate_revision.strip()),
        None,
    )
    if matched is None:
        return {"ok": False, "status": "review_evaluation_binding_mismatch"}

    entries = portable_skill_lifecycle.list()
    staged = next((item for item in entries if item.get("name") == skill_name.strip()), None)
    if not staged or staged.get("status") != "quarantined":
        return {"ok": False, "status": "skill_not_quarantined"}
    if staged.get("sha256") != evaluation.get("candidate_fingerprint"):
        return {"ok": False, "status": "staged_skill_fingerprint_mismatch"}
    if staged.get("tool_permissions") != [] or staged.get("network_access") is not False or staged.get("code_execution") is not False:
        return {"ok": False, "status": "skill_capability_boundary_invalid"}

    activation = portable_skill_lifecycle.request_activation(skill_name.strip(), actor_role="admin")
    if not isinstance(activation, dict) or activation.get("ok") is not True:
        return {"ok": False, "status": "activation_request_not_created", "detail": activation}
    return {
        "ok": True,
        "status": "separate_activation_review_pending",
        "evaluation_id": evaluation_id.strip(),
        "evaluation_sha256": digest,
        "effectiveness_review_request_id": review_request_id.strip(),
        "activation_request_id": activation.get("request_id"),
        "activation_request_status": activation.get("status"),
        "skill_name": skill_name.strip(),
        "activation_performed": False,
        "instruction_context_enabled": False,
        "worker_permissions_changed": False,
        "network_access_granted": False,
        "code_execution_granted": False,
    }
