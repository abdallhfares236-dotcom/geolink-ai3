"""Authenticated GitHub Actions entrypoint for task-scoped free-model approvals.

This CLI grants only pinned free-only OpenRouter or Gemini approvals for an
existing queued task. It never accepts provider permissions from task payloads
or user-supplied actor IDs.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from typing import Any
from uuid import uuid4

from postgres_provider_approval_store import PostgreSQLProviderApprovalStore
from provider_registry import FREE_MODEL_ALLOWLIST
from postgres_task_queue import PostgreSQLTaskQueue


def _trusted_actor(value: str) -> str:
    """Accept only an authenticated GitHub actor named in the admin allowlist."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", value.strip()):
        raise ValueError("authenticated GitHub actor identity is required")
    actor = value.strip()
    allowlist = os.getenv("GEOLINK_PROVIDER_APPROVER_ALLOWLIST", "")
    approved = {item.strip().casefold() for item in allowlist.split(",") if item.strip()}
    if not approved:
        raise PermissionError("provider approval approver allowlist is not configured")
    if actor.casefold() not in approved:
        raise PermissionError("authenticated GitHub actor is not an approved provider approver")
    slug = re.sub(r"[^a-z0-9_.-]+", "-", actor.lower()).strip("-")
    return ("github-" + slug)[:120]


def grant_task_approval(
    queue: Any,
    store: Any,
    *,
    task_id: str,
    model_name: str,
    approved_by: str,
    provider: str = "openrouter",
    ttl_seconds: int = 3600,
    reason: str = "",
) -> dict[str, Any]:
    """Approve and promote exactly one queued task onto a pinned free-only provider route."""
    actor = _trusted_actor(approved_by)
    if not isinstance(provider, str) or provider not in {"openrouter", "gemini"}:
        raise ValueError("provider must be openrouter or gemini")
    if not isinstance(model_name, str) or not model_name:
        raise ValueError("an explicit free-only model ID is required")
    if provider == "openrouter":
        if not model_name.endswith(":free") or model_name == "explicit-model:free":
            raise ValueError("OpenRouter model must be a concrete :free model ID")
    elif model_name not in FREE_MODEL_ALLOWLIST["gemini"]:
        raise ValueError("Gemini model must be in the pinned free-only model allowlist")
    job = queue.get_by_task_id(task_id)
    if job is None:
        raise ValueError("task_id does not match a queued task")
    original_route = job.get("task_type")
    if (job.get("status") != "queued" or not isinstance(original_route, str)
            or not re.fullmatch(r"ai\.task(?:\.[a-z0-9_-]+)*", original_route)
            or original_route.startswith("ai.task.approved.")):
        raise ValueError("only queued, unapproved ai.task specialist jobs can receive approval")
    payload = job.get("payload")
    request = payload.get("task_request") if isinstance(payload, dict) else None
    if not isinstance(request, dict) or request.get("task_id") != task_id:
        raise ValueError("queued task request identity is invalid")
    if request.get("task_type") != original_route:
        raise ValueError("queued task payload route does not match the queue route")
    requested_provider = request.get("preferred_provider")
    if requested_provider not in (None, provider):
        raise ValueError("task is explicitly routed to a different provider")
    requested_model = request.get("model_name")
    if requested_model not in (None, model_name):
        raise ValueError("approved model does not match the task's explicit model")
    approval_id = "gh-" + uuid4().hex
    record = store.grant(
        approval_id=approval_id,
        task_id=task_id,
        approved_by=actor,
        allowed_providers=(provider,),
        allowed_models=(model_name,),
        allow_paid_calls=False,
        allow_free_calls=True,
        ttl_seconds=ttl_seconds,
        reason=reason,
    )
    try:
        promoted = queue.promote_task_for_provider_approval(
            task_id, provider=provider, model_name=model_name
        )
    except Exception:
        try:
            store.revoke(
                approval_id,
                revoked_by=actor,
                reason="queue promotion failed; approval rollback attempted",
            )
        except Exception:
            # The generic queue route is not claimable by the approved provider worker.
            # Preserve the promotion error; an operator can reconcile the orphan record.
            pass
        raise
    return {**record, "queue_task_type": promoted["task_type"]}


def revoke_task_approval(
    queue: Any,
    store: Any,
    *,
    approval_id: str,
    task_id: str,
    revoked_by: str,
    reason: str = "",
) -> dict[str, Any]:
    """Revoke an approval and demote the task if it has not been claimed."""
    actor = _trusted_actor(revoked_by)
    record = store.get_by_approval_id(approval_id)
    if record is None or record.get("task_id") != task_id:
        raise ValueError("approval ID does not belong to the supplied task ID")
    providers = record.get("allowed_providers")
    if not isinstance(providers, list) or len(providers) != 1 or providers[0] not in {"openrouter", "gemini"}:
        raise ValueError("approval provider binding is invalid")
    revoked = store.revoke(
        approval_id,
        revoked_by=actor,
        reason=reason,
    )
    if not revoked:
        raise ValueError("approval was not found or is already revoked")
    demoted = queue.revoke_task_for_provider_approval(task_id, provider=providers[0])
    return {"status": "revoked", "approval_id": approval_id, "task_id": task_id, "queue_demoted": demoted}



def _safe_objective_preview(value: Any, *, max_length: int = 180) -> str:
    """Return a short queue-inbox preview with common credential forms redacted."""
    if not isinstance(value, str):
        return ""
    safe = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [REDACTED]", value)
    safe = re.sub(
        r"(?i)\b([A-Za-z0-9_-]*(?:api[_-]?key|token|password|secret|authorization))\b\s*[:=]\s*[^\s,;]+",
        r"\1=[REDACTED]",
        safe,
    )
    return " ".join(safe.split())[:max_length]


def list_pending_approvals(queue: Any, *, limit: int = 10) -> dict[str, Any]:
    """List recent queued tasks eligible for a human's free-only provider review.

    The inbox reads at most the newest 500 queue records and returns only bounded,
    redacted metadata. It never grants approval or changes task routing.
    """
    if not callable(getattr(queue, "list_jobs", None)):
        raise TypeError("queue must implement list_jobs")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")

    jobs = queue.list_jobs(limit=500)
    if not isinstance(jobs, list):
        raise ValueError("queue list_jobs must return a list")
    candidates: list[dict[str, Any]] = []
    for job in jobs:
        if not isinstance(job, dict) or job.get("status") != "queued":
            continue
        route = job.get("task_type")
        if (not isinstance(route, str)
                or not re.fullmatch(r"ai\.task(?:\.[a-z0-9_-]+)*", route)
                or route.startswith("ai.task.approved.")):
            continue
        payload = job.get("payload")
        request = payload.get("task_request") if isinstance(payload, dict) else None
        if not isinstance(request, dict):
            continue
        task_id = request.get("task_id")
        if (not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", task_id)
                or request.get("task_type") != route):
            continue
        requested_provider = request.get("preferred_provider")
        if requested_provider not in (None, "openrouter", "gemini"):
            continue
        model_name = request.get("model_name")
        if model_name is not None:
            if not isinstance(model_name, str) or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", model_name
            ):
                continue
            if requested_provider == "openrouter" and (
                not model_name.endswith(":free") or model_name == "explicit-model:free"
            ):
                continue
            if requested_provider == "gemini" and model_name not in FREE_MODEL_ALLOWLIST["gemini"]:
                continue
            if requested_provider is None and not (
                (model_name.endswith(":free") and model_name != "explicit-model:free")
                or model_name in FREE_MODEL_ALLOWLIST["gemini"]
            ):
                continue
        candidates.append({
            "task_id": task_id,
            "provider": requested_provider,
            "task_type": route,
            "created_at": job.get("created_at"),
            "model_name": model_name,
            "objective_preview": _safe_objective_preview(request.get("objective")),
        })

    return {
        "status": "pending",
        "count": min(len(candidates), limit),
        "scanned_records": len(jobs),
        "scan_limit": 500,
        "has_more_candidates": len(candidates) > limit,
        "tasks": candidates[:limit],
    }

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Administer task-scoped free-model approvals")
    subparsers = parser.add_subparsers(dest="operation", required=True)
    grant = subparsers.add_parser("grant")
    grant.add_argument("--task-id", required=True)
    grant.add_argument("--model-name", required=True)
    grant.add_argument("--provider", choices=("openrouter", "gemini"), default="openrouter")
    grant.add_argument("--ttl-seconds", type=int, default=3600)
    grant.add_argument("--reason", default="")
    revoke = subparsers.add_parser("revoke")
    revoke.add_argument("--approval-id", required=True)
    revoke.add_argument("--task-id", required=True)
    revoke.add_argument("--reason", default="")
    listing = subparsers.add_parser("list")
    listing.add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)

    database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
    actor = os.getenv("GITHUB_ACTOR", "").strip()
    if not database_url or not actor:
        raise SystemExit("GEOLINK_DATABASE_URL and authenticated GITHUB_ACTOR are required")

    queue = PostgreSQLTaskQueue(database_url)
    store = None
    try:
        if args.operation == "list":
            output = list_pending_approvals(queue, limit=args.limit)
        else:
            store = PostgreSQLProviderApprovalStore(database_url)
            if args.operation == "grant":
                record = grant_task_approval(
                    queue, store,
                    task_id=args.task_id,
                    model_name=args.model_name,
                    approved_by=actor,
                    provider=args.provider,
                    ttl_seconds=args.ttl_seconds,
                    reason=args.reason,
                )
                output = {
                    "status": "approved",
                    "approval_id": record["approval_id"],
                    "task_id": record["task_id"],
                    "allowed_providers": record["allowed_providers"],
                    "allowed_models": record["allowed_models"],
                    "expires_at": record["expires_at"],
                    "queue_task_type": record["queue_task_type"],
                }
            else:
                output = revoke_task_approval(
                    queue, store,
                    approval_id=args.approval_id,
                    task_id=args.task_id,
                    revoked_by=actor,
                    reason=args.reason,
                )
        print(json.dumps(output, sort_keys=True))
        return 0
    finally:
        queue.close()
        if store is not None:
            store.close()


if __name__ == "__main__":
    raise SystemExit(main())

