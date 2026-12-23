"""Trusted GitHub Actions inbox and decision path for portable-skill approvals."""
from __future__ import annotations

import argparse
import json
import os
import re
from collections.abc import Mapping
from typing import Any

from approval_store_factory import create_approval_service_from_environment

TOOL_NAME = "skill.portable.activate"
REPOSITORY = "abdallhfares236-dotcom/geolink-ai3"
_ACTOR = re.compile(r"^[A-Za-z0-9-]{1,39}$")


def trusted_admin_principal(environ: Mapping[str, str]) -> dict[str, str]:
    """Derive admin identity only from a first-attempt main-branch Actions dispatch."""
    actor = str(environ.get("GITHUB_ACTOR", "")).strip()
    allowlist = {
        item.strip().casefold()
        for item in str(environ.get("GEOLINK_PORTABLE_SKILL_APPROVER_ALLOWLIST", "")).split(",")
        if item.strip()
    }
    if (
        environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or environ.get("GITHUB_REF") != "refs/heads/main"
        or environ.get("GITHUB_REPOSITORY") != REPOSITORY
        or environ.get("GITHUB_RUN_ATTEMPT") != "1"
        or environ.get("GEOLINK_GITHUB_TRIGGERING_ACTOR") != actor
        or not _ACTOR.fullmatch(actor)
        or not allowlist
        or actor.casefold() not in allowlist
    ):
        raise PermissionError("trusted portable-skill approval context is unavailable")
    return {"authenticated": True, "subject": "github:" + actor, "role": "admin"}


def list_portable_skill_approvals(store: Any, *, limit: int = 20) -> list[dict[str, Any]]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    # Filter after a bounded scan so unrelated approval types cannot hide skill requests.
    rows = store.list_requests(status="pending", limit=500)
    filtered = [
        {
            key: row.get(key)
            for key in (
                "request_id", "tool_name", "actor_role", "requested_by",
                "status", "requested_at", "expires_at",
            )
        }
        for row in rows
        if row.get("tool_name") == TOOL_NAME
    ]
    return filtered[:limit]


def decide_portable_skill_approval(service: Any, request_id: str, *, decision: str, reason: str = ""):
    request = service.store.get_request(request_id)
    if not request or request.get("tool_name") != TOOL_NAME:
        return {"ok": False, "status": "not_found"}
    return service.decide(request_id, decision=decision, reason=reason)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Review portable Agent Skill activation requests")
    sub = parser.add_subparsers(dest="operation", required=True)
    listing = sub.add_parser("list")
    listing.add_argument("--limit", type=int, default=20)
    decide = sub.add_parser("decide")
    decide.add_argument("--request-id", required=True)
    decide.add_argument("--decision", choices=("approve", "reject"), required=True)
    decide.add_argument("--reason", default="")
    args = parser.parse_args(argv)

    env = os.environ
    principal = trusted_admin_principal(env)
    if env.get("GEOLINK_APPROVAL_BACKEND") != "postgresql":
        raise SystemExit("GEOLINK_APPROVAL_BACKEND=postgresql is required")
    service = create_approval_service_from_environment(
        environ=env, principal_provider=lambda: principal
    )
    try:
        if args.operation == "list":
            output = {"status": "pending", "requests": list_portable_skill_approvals(service.store, limit=args.limit)}
        else:
            output = decide_portable_skill_approval(
                service, args.request_id, decision=args.decision, reason=args.reason
            )
        print(json.dumps(output, sort_keys=True, default=str))
        return 0 if output.get("ok", True) else 1
    finally:
        close = getattr(service.store, "close", None)
        if callable(close):
            close()


if __name__ == "__main__":
    raise SystemExit(main())
