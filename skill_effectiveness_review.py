"""Human review workflow for persisted skill-effectiveness evaluations.

A review decision records human disposition only. It never activates a skill,
changes worker permissions, or authorizes runtime dispatch.
"""
from __future__ import annotations

from typing import Any

TOOL_NAME = "skill.effectiveness.review"
REQUESTED_BY = "geolink:skill-effectiveness-review"

_REVIEW_DEFINITION = {
    "name": TOOL_NAME,
    "version": 1,
    "description": "Review an immutable skill-effectiveness evaluation record.",
    "review_only": True,
    "activation_mode": "none",
    "skill_mutation": False,
    "worker_dispatch": False,
    "permission_changes": False,
}


def _evaluation_record(evaluation_store: Any, evaluation_id: str) -> dict[str, Any]:
    getter = getattr(evaluation_store, "get", None)
    if not callable(getter):
        raise TypeError("evaluation_store must expose get")
    if not isinstance(evaluation_id, str) or not evaluation_id.strip() or len(evaluation_id) > 200:
        raise ValueError("evaluation_id must be a non-empty bounded string")
    row = getter(evaluation_id.strip())
    if not isinstance(row, dict) or not isinstance(row.get("evaluation"), dict):
        raise LookupError("persisted skill evaluation was not found")
    evaluation = row["evaluation"]
    stored_digest = row.get("evaluation_sha256")
    if not isinstance(stored_digest, str) or stored_digest != _digest(row["evaluation"]):
        raise ValueError("persisted evaluation integrity digest does not match its payload")
    if evaluation.get("automatic_promotion") is not False:
        raise PermissionError("only non-promoting evaluations may enter human review")
    if evaluation.get("human_review_required") is not True:
        raise ValueError("evaluation does not require human review")
    return row


def request_skill_effectiveness_review(
    evaluation_store: Any,
    approval_service: Any,
    *,
    evaluation_id: str,
    ttl_seconds: int = 86400,
) -> dict[str, Any]:
    """Create or reuse an approval request bound to the exact persisted result."""
    row = _evaluation_record(evaluation_store, evaluation_id)
    store = getattr(approval_service, "store", None)
    if store is None or not callable(getattr(store, "create_request", None)):
        raise TypeError("approval_service must expose a durable approval store")
    evaluation = row["evaluation"]
    digest = row["evaluation_sha256"]
    arguments = {
        "evaluation_id": evaluation_id.strip(),
        "evaluation_sha256": digest,
        "benchmark_id": evaluation["benchmark_id"],
        "candidate_revision": evaluation["candidate_revision"],
        "evaluation_status": evaluation["status"],
    }

    # Reuse an outstanding request for this exact immutable evaluation.
    for prior in store.list_requests(status="pending", limit=500):
        if prior.get("tool_name") != TOOL_NAME or prior.get("requested_by") != REQUESTED_BY:
            continue
        full = store.get_request(prior.get("request_id", ""))
        if (
            full
            and full.get("arguments_digest") == _digest(arguments)
            and full.get("definition_digest") == _digest(_REVIEW_DEFINITION)
        ):
            return {"ok": True, "status": "pending", "request_id": full["request_id"], "reused": True}

    request = approval_service.request(
        tool_name=TOOL_NAME,
        actor_role="admin",
        requested_by=REQUESTED_BY,
        arguments=arguments,
        definition=_REVIEW_DEFINITION,
        ttl_seconds=ttl_seconds,
    )
    return {
        "ok": True,
        "status": "pending",
        "request_id": request["request_id"],
        "evaluation_id": evaluation_id.strip(),
        "evaluation_sha256": digest,
        "reused": False,
        "activation_performed": False,
    }


def _digest(value: dict[str, Any]) -> str:
    import hashlib
    import json
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def list_skill_effectiveness_reviews(store: Any, *, status: str = "pending", limit: int = 20) -> list[dict[str, Any]]:
    if status not in {"pending", "approved", "rejected", "expired", "consumed"}:
        raise ValueError("unsupported review status")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    rows = store.list_requests(status=status, limit=500)
    return [
        {
            key: row.get(key)
            for key in ("request_id", "tool_name", "actor_role", "requested_by", "status", "requested_at", "expires_at")
        }
        for row in rows
        if row.get("tool_name") == TOOL_NAME
    ][:limit]


def decide_skill_effectiveness_review(
    approval_service: Any,
    request_id: str,
    *,
    decision: str,
    reason: str = "",
) -> dict[str, Any]:
    store = getattr(approval_service, "store", None)
    getter = getattr(store, "get_request", None)
    if not callable(getter):
        raise TypeError("approval_service must expose a durable approval store")
    request = getter(request_id)
    if not request or request.get("tool_name") != TOOL_NAME:
        return {"ok": False, "status": "not_found"}
    result = approval_service.decide(request_id, decision=decision, reason=reason)
    if not isinstance(result, dict):
        raise RuntimeError("approval service returned an invalid decision result")
    return {**result, "activation_performed": False, "worker_permissions_changed": False}
