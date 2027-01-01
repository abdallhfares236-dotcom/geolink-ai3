"""Record a human workforce lifecycle decision from a trusted GitHub Actions dispatch."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from typing import Any, Mapping

from sqlalchemy import create_engine

from executive_management_store import ExecutiveManagementStore
from github_actions_approval import GitHubActionsApprovalVerifier
from workforce_lifecycle import WorkforceLifecycleStore
from postgres_workforce_staging_evidence import PostgreSQLWorkforceStagingEvidenceVerifier
from postgres_agent_evaluation_ledger import PostgreSQLEvaluationLedger
from workforce_worker_bindings import binding_for_proposal, worker_code_fingerprint


_ALLOWED_DISPATCH_ACTIONS = {"request_changes", "reject", "approve_staging", "start_retraining", "retire"}
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret|authorization|client[_-]?secret|private[_-]?key)"
    r"\s*[:=]\s*\S+|\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"
)


def validate_dispatch_input(action: str, reason: str) -> None:
    if action not in _ALLOWED_DISPATCH_ACTIONS:
        raise ValueError("action is not enabled in the workforce review workflow")
    if not isinstance(reason, str) or len(reason) > 500:
        raise ValueError("reason must be at most 500 characters")
    if _SECRET_ASSIGNMENT.search(reason):
        raise ValueError("reason must not contain credentials or bearer tokens")


def record_dispatch_decision(
    *,
    database_url: str,
    expected_repository: str,
    proposal_id: str,
    action: str,
    reason: str,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Record only non-activation lifecycle decisions from an authenticated dispatch."""
    if not isinstance(database_url, str) or not database_url.startswith(
        ("postgresql://", "postgresql+psycopg://", "postgres://")
    ):
        raise ValueError("a shared PostgreSQL GEOLINK_DATABASE_URL is required")
    validate_dispatch_input(action, reason)
    env = dict(os.environ if environ is None else environ)
    engine = create_engine(database_url, pool_pre_ping=True, future=True)
    try:
        executive_store = ExecutiveManagementStore(engine)
        proposal_record = executive_store.get_workforce_proposal(proposal_id)
        if proposal_record is None:
            raise ValueError("workforce proposal was not found")
        proposal = proposal_record["proposal"]
        if (
            not isinstance(proposal, dict)
            or proposal.get("proposal_id") != proposal_id
            or proposal.get("requires_human_approval") is not True
            or proposal.get("activation_performed") is not False
        ):
            raise ValueError("proposal is not an approval-gated inactive workforce proposal")

        verifier = GitHubActionsApprovalVerifier(
            expected_repository=expected_repository,
            environ=env,
        )
        receipt = verifier.receipt_for(proposal_id, action)
        run_id = env["GITHUB_RUN_ID"]
        event_material = f"{run_id}:{proposal_id}:{action}"
        event_id = "gha-" + hashlib.sha256(event_material.encode("utf-8")).hexdigest()[:48]
        run_url = (
            env.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
            + "/" + expected_repository + "/actions/runs/" + run_id
        )
        details = {"reason": reason.strip(), "workflow_run_url": run_url}
        staging_verifier = None
        if action == "approve_staging":
            staging_verifier = PostgreSQLWorkforceStagingEvidenceVerifier(
                engine,
                repository=expected_repository,
                token=env.get("ACTIONS_READ_TOKEN", "").strip(),
            )
            details.update(staging_verifier.approval_details(proposal_id))
            binding = binding_for_proposal(
                proposal_id,
                code_fingerprint=worker_code_fingerprint(),
            )
            if binding is None:
                raise ValueError("proposal is not bound to a code-reviewed trusted worker skill")
            evaluation_decision = PostgreSQLEvaluationLedger(engine).promotion_decision(
                binding.worker_id
            )
            if (
                evaluation_decision.get("eligible_for_review") is not True
                or evaluation_decision.get("agent_id") != binding.worker_id
            ):
                raise ValueError(
                    "staging evaluation evidence is not eligible for human approval: "
                    + json.dumps(evaluation_decision, sort_keys=True, default=str)
                )
            details["worker_id"] = binding.worker_id
            details["worker_code_fingerprint"] = binding.worker_code_fingerprint
            details["evaluation_decision"] = evaluation_decision
        lifecycle = WorkforceLifecycleStore(
            engine,
            approval_verifier=verifier,
            staging_evidence_verifier=staging_verifier,
        )
        result = lifecycle.record_decision(
            proposal_id=proposal_id,
            event_id=event_id,
            action=action,
            approval_receipt=receipt,
            details=details,
        )
        return {
            "status": "recorded",
            "proposal_id": proposal_id,
            "action": action,
            "event_id": event_id,
            "result": result,
            "activation_performed": False,
            "run_url": run_url,
        }
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Record a trusted human workforce review decision."
    )
    parser.add_argument("--proposal-id", required=True)
    parser.add_argument("--action", required=True, choices=sorted(_ALLOWED_DISPATCH_ACTIONS))
    parser.add_argument("--reason", default="")
    args = parser.parse_args(argv)
    database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
    expected_repository = os.getenv("GEOLINK_APPROVAL_REPOSITORY", "").strip()
    result = record_dispatch_decision(
        database_url=database_url,
        expected_repository=expected_repository,
        proposal_id=args.proposal_id,
        action=args.action,
        reason=args.reason,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
