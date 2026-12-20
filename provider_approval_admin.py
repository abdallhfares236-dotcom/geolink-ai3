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
    """Approve exactly one existing queued task for one explicit free model."""
    job = queue.get_by_task_id(task_id)
    if job is None:
        raise ValueError("task_id does not match a queued task")
    if job.get("status") != "queued":
        raise ValueError("only queued tasks can receive a new provider approval")
    payload = job.get("payload")
    request = payload.get("task_request") if isinstance(payload, dict) else None
    if not isinstance(request, dict) or request.get("task_id") != task_id:
        raise ValueError("queued task request identity is invalid")
    requested_provider = request.get("preferred_provider")
    if requested_provider not in (None, "openrouter"):
        raise ValueError("task is explicitly routed to a different provider")
    requested_model = request.get("model_name")
    if requested_model not in (None, model_name):
        raise ValueError("approved model does not match the task's explicit model")
    approval_id = "gh-" + uuid4().hex
    return store.grant(
        approval_id=approval_id,
        task_id=task_id,
        approved_by=_trusted_actor(approved_by),
        allowed_providers=("openrouter",),
        allowed_models=(model_name,),
        allow_paid_calls=False,
        allow_free_calls=True,
        ttl_seconds=ttl_seconds,
        reason=reason,
    )


def revoke_task_approval(store: Any, *, approval_id: str, revoked_by: str, reason: str = "") -> bool:
    return bool(store.revoke(
        approval_id,
        revoked_by=_trusted_actor(revoked_by),
        reason=reason,
    ))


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
            }
        else:
            revoked = revoke_task_approval(
                store,
                approval_id=args.approval_id,
                revoked_by=actor,
                reason=args.reason,
            )
            if not revoked:
                raise ValueError("approval was not found or is no longer active")
            output = {"status": "revoked", "approval_id": args.approval_id}
        print(json.dumps(output, sort_keys=True))
        return 0
    finally:
        queue.close()
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
