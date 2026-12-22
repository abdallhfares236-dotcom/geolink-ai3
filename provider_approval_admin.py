"""Authenticated GitHub Actions entrypoint for task-scoped free-model approvals.

This CLI grants only free-only OpenRouter approvals for an existing queued task.
It never accepts provider permissions from task payloads or user-supplied actor IDs.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from typing import Any
from uuid import uuid4

from postgres_provider_approval_store import PostgreSQLProviderApprovalStore
from postgres_task_queue import PostgreSQLTaskQueue


def _trusted_actor(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("GitHub actor identity is required")
    slug = re.sub(r"[^a-z0-9_.-]+", "-", value.strip().lower()).strip("-")
    if not slug:
        raise ValueError("GitHub actor identity is invalid")
    return ("github-" + slug)[:120]


def grant_task_approval(
    queue: Any,
    store: Any,
    *,
    task_id: str,
    model_name: str,
    approved_by: str,
    ttl_seconds: int = 3600,
    reason: str = "",
) -> dict[str, Any]:
    """Approve and promote exactly one queued task onto the free OpenRouter route."""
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
    if requested_provider not in (None, "openrouter"):
        raise ValueError("task is explicitly routed to a different provider")
    requested_model = request.get("model_name")
    if requested_model not in (None, model_name):
        raise ValueError("approved model does not match the task's explicit model")
    actor = _trusted_actor(approved_by)
    approval_id = "gh-" + uuid4().hex
    record = store.grant(
        approval_id=approval_id,
        task_id=task_id,
        approved_by=actor,
        allowed_providers=("openrouter",),
        allowed_models=(model_name,),
        allow_paid_calls=False,
        allow_free_calls=True,
        ttl_seconds=ttl_seconds,
        reason=reason,
    )
    try:
        promoted = queue.promote_task_for_provider_approval(
            task_id, provider="openrouter", model_name=model_name
        )
    except Exception:
        try:
            store.revoke(
                approval_id,
                revoked_by=actor,
                reason="queue promotion failed; approval rollback attempted",
            )
        except Exception:
            # The generic queue route is not claimable by the OpenRouter worker.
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
    record = store.get_by_approval_id(approval_id)
    if record is None or record.get("task_id") != task_id:
        raise ValueError("approval ID does not belong to the supplied task ID")
    revoked = store.revoke(
        approval_id,
        revoked_by=_trusted_actor(revoked_by),
        reason=reason,
    )
    if not revoked:
        raise ValueError("approval was not found or is already revoked")
    demoted = queue.revoke_task_for_provider_approval(task_id, provider="openrouter")
    return {"status": "revoked", "approval_id": approval_id, "task_id": task_id, "queue_demoted": demoted}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Administer task-scoped free-model approvals")
    subparsers = parser.add_subparsers(dest="operation", required=True)
    grant = subparsers.add_parser("grant")
    grant.add_argument("--task-id", required=True)
    grant.add_argument("--model-name", required=True)
    grant.add_argument("--ttl-seconds", type=int, default=3600)
    grant.add_argument("--reason", default="")
    revoke = subparsers.add_parser("revoke")
    revoke.add_argument("--approval-id", required=True)
    revoke.add_argument("--task-id", required=True)
    revoke.add_argument("--reason", default="")
    args = parser.parse_args(argv)

    database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
    actor = os.getenv("GITHUB_ACTOR", "").strip()
    if not database_url or not actor:
        raise SystemExit("GEOLINK_DATABASE_URL and authenticated GITHUB_ACTOR are required")

    queue = PostgreSQLTaskQueue(database_url)
    store = PostgreSQLProviderApprovalStore(database_url)
    try:
        if args.operation == "grant":
            record = grant_task_approval(
                queue, store,
                task_id=args.task_id,
                model_name=args.model_name,
                approved_by=actor,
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
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())

