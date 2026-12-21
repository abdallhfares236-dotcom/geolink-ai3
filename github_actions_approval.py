"""Trusted approval receipts derived only from GitHub Actions runtime identity.

This adapter is intentionally restricted to a manual workflow_dispatch on main.
It does not accept actor identity, repository, or run context from task payloads.
The approver allowlist must be configured by a repository administrator.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import hashlib
import json
import os
import re
from typing import Any


_ALLOWED_ACTIONS = {
    "request_changes", "reject", "approve_staging", "start_retraining", "retire",
}
_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_ACTOR = re.compile(r"^[A-Za-z0-9-]{1,39}$")
_PROPOSAL = re.compile(r"^[A-Za-z0-9_.:-]{1,160}$")


class GitHubActionsApprovalVerifier:
    """Verify a proposal-bound approval from a first-attempt main-branch dispatch.

    The receipt is accepted only when it exactly matches trusted runner environment
    context and the authenticated GitHub actor is in an explicit administrator-
    managed allowlist. Re-runs, push events, non-main refs, actor mismatches, and
    unlisted users fail closed.
    """

    def __init__(
        self,
        *,
        expected_repository: str,
        approved_actors: Iterable[str] | None = None,
        environ: Mapping[str, str] | None = None,
        expected_workflow: str = "GeoLink Workforce Approval",
    ) -> None:
        if not isinstance(expected_repository, str) or not _REPOSITORY.fullmatch(expected_repository):
            raise ValueError("expected_repository must be owner/repository")
        if not isinstance(expected_workflow, str) or not expected_workflow.strip():
            raise ValueError("expected_workflow is required")
        self.expected_repository = expected_repository
        self.expected_workflow = expected_workflow
        self.environ = dict(os.environ if environ is None else environ)
        if approved_actors is None:
            raw = self.environ.get("GEOLINK_WORKFORCE_APPROVER_ALLOWLIST", "")
            values = raw.split(",")
        else:
            values = list(approved_actors)
        normalized = set()
        for actor in values:
            if not isinstance(actor, str):
                raise ValueError("approved actor names must be strings")
            candidate = actor.strip()
            if candidate:
                if not _ACTOR.fullmatch(candidate):
                    raise ValueError("approved actor name is invalid")
                normalized.add(candidate.casefold())
        self.approved_actors = frozenset(normalized)

    def _trusted_context(self) -> dict[str, str] | None:
        env = self.environ
        actor = env.get("GITHUB_ACTOR", "").strip()
        triggering_actor = env.get("GEOLINK_GITHUB_TRIGGERING_ACTOR", "").strip()
        run_id = env.get("GITHUB_RUN_ID", "").strip()
        if (
            env.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or env.get("GITHUB_REF") != "refs/heads/main"
            or env.get("GITHUB_WORKFLOW") != self.expected_workflow
            or env.get("GITHUB_RUN_ATTEMPT") != "1"
            or env.get("GITHUB_REPOSITORY") != self.expected_repository
            or not _ACTOR.fullmatch(actor)
            or triggering_actor != actor
            or not run_id.isdigit()
            or not self.approved_actors
            or actor.casefold() not in self.approved_actors
        ):
            return None
        return {
            "provider": "github_actions",
            "repository": self.expected_repository,
            "workflow": self.expected_workflow,
            "event_name": "workflow_dispatch",
            "ref": "refs/heads/main",
            "run_id": run_id,
            "run_attempt": "1",
            "actor": actor,
        }

    def receipt_for(self, proposal_id: str, action: str) -> dict[str, str]:
        """Build a receipt from runner context; callers cannot supply identity fields."""
        if not isinstance(proposal_id, str) or not _PROPOSAL.fullmatch(proposal_id):
            raise ValueError("proposal_id is invalid")
        if action not in _ALLOWED_ACTIONS:
            raise ValueError("unsupported workforce lifecycle action")
        context = self._trusted_context()
        if context is None:
            raise PermissionError("trusted GitHub Actions approval context is unavailable")
        return {**context, "proposal_id": proposal_id, "action": action}

    def __call__(
        self, receipt: Any, proposal_id: str, action: str,
    ) -> dict[str, str] | None:
        try:
            expected = self.receipt_for(proposal_id, action)
        except (TypeError, ValueError, PermissionError):
            return None
        if not isinstance(receipt, Mapping) or dict(receipt) != expected:
            return None
        actor = expected["actor"]
        canonical = json.dumps(expected, sort_keys=True, separators=(",", ":"))
        receipt_id = "gha-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:48]
        return {"actor_id": "github:" + actor, "receipt_id": receipt_id}
