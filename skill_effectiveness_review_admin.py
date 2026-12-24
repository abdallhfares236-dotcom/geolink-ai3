"""Trusted GitHub Actions interface for skill-effectiveness human reviews."""
from __future__ import annotations

import argparse
import json
import os

from approval_store_factory import create_approval_service_from_environment
from portable_skill_approval_admin import trusted_admin_principal
from postgres_skill_effectiveness_store import PostgreSQLSkillEffectivenessStore
from skill_effectiveness_review import (
    decide_skill_effectiveness_review,
    list_skill_effectiveness_reviews,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Review persisted GeoLink skill effectiveness evaluations")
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
    evaluation_store = PostgreSQLSkillEffectivenessStore(str(env.get("GEOLINK_DATABASE_URL", "")).strip())
    try:
        if args.operation == "list":
            output = {
                "status": "pending",
                "requests": list_skill_effectiveness_reviews(
                    service.store, evaluation_store, status="pending", limit=args.limit
                ),
            }
        else:
            output = decide_skill_effectiveness_review(
                service, args.request_id, decision=args.decision, reason=args.reason
            )
        print(json.dumps(output, sort_keys=True, default=str))
        return 0 if output.get("ok", True) else 1
    finally:
        evaluation_store.close()
        close = getattr(service.store, "close", None)
        if callable(close):
            close()


if __name__ == "__main__":
    raise SystemExit(main())
