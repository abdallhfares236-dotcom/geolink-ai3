"""Code-reviewed bindings from executive workforce proposals to trusted skills.

Proposal text is never executable. Only exact, code-defined proposal prefixes
may bind an existing built-in skill to the lifecycle/readiness gate.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import re
from typing import Any

from sqlalchemy import text

from agent_capability_framework import SkillRegistry


# The executive proposal IDs are evidence-derived, hash-suffixed identifiers.
# Their prefixes map only to existing trusted skills already shipped in code.
PROPOSAL_PREFIX_TO_SKILL_ID = {
    "staff-observed-queue-failed_tasks-": "coordination",
    "staff-observed-runtime-telemetry_gaps-": "coordination",
}


class WorkforceWorkerBindingError(RuntimeError):
    """Raised when the trusted proposal-to-skill registry cannot be resolved."""


@dataclass(frozen=True)
class WorkforceWorkerBinding:
    proposal_id: str
    skill_id: str
    base_worker_id: str
    worker_id: str
    lifecycle_status: str


def skill_id_for_proposal(proposal_id: str) -> str | None:
    if not isinstance(proposal_id, str) or not proposal_id.strip():
        return None
    matches = [
        (prefix, skill_id)
        for prefix, skill_id in PROPOSAL_PREFIX_TO_SKILL_ID.items()
        if proposal_id.startswith(prefix)
    ]
    if len(matches) > 1:
        raise WorkforceWorkerBindingError("proposal prefix is ambiguous")
    return matches[0][1] if matches else None


def binding_for_proposal(
    proposal_id: str,
    *,
    head_sha: str,
    registry: SkillRegistry | None = None,
    lifecycle_status: str = "proposed",
) -> WorkforceWorkerBinding | None:
    skill_id = skill_id_for_proposal(proposal_id)
    if skill_id is None:
        return None
    if not isinstance(head_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", head_sha):
        raise WorkforceWorkerBindingError("a full main-branch commit SHA is required")
    skills = registry or SkillRegistry()
    skill = skills.get(skill_id)
    if skill is None:
        raise WorkforceWorkerBindingError(
            f"trusted skill {skill_id!r} is not registered"
        )
    suffix = sha256(f"{proposal_id}:{head_sha}".encode("utf-8")).hexdigest()[:10]
    return WorkforceWorkerBinding(
        proposal_id=proposal_id,
        skill_id=skill_id,
        base_worker_id=skill.worker_id,
        worker_id=f"{skill.worker_id}--{suffix}",
        lifecycle_status=lifecycle_status,
    )


def resolve_active_proposal_bindings(
    engine: Any,
    *,
    head_sha: str,
    registry: SkillRegistry | None = None,
) -> dict[str, WorkforceWorkerBinding]:
    """Resolve one non-rejected proposal per skill; prefer human-staged proposals."""
    skills = registry or SkillRegistry()
    bindings: dict[str, WorkforceWorkerBinding] = {}
    prefixes_by_skill: dict[str, list[str]] = {}
    for prefix, skill_id in PROPOSAL_PREFIX_TO_SKILL_ID.items():
        prefixes_by_skill.setdefault(skill_id, []).append(prefix)

    for skill_id, prefixes in prefixes_by_skill.items():
        candidates: list[dict[str, Any]] = []
        with engine.connect() as connection:
            for prefix in prefixes:
                rows = connection.execute(text("""
                    SELECT p.proposal_id,
                           COALESCE(h.status, 'proposed') AS lifecycle_status,
                           p.created_at
                    FROM geolink_workforce_proposals AS p
                    LEFT JOIN geolink_workforce_lifecycle_heads AS h
                      ON h.proposal_id = p.proposal_id
                    WHERE substr(p.proposal_id, 1, LENGTH(:prefix)) = :prefix
                      AND COALESCE(h.status, 'proposed') NOT IN ('rejected', 'retired', 'changes_requested', 'retraining')
                    ORDER BY
                      CASE WHEN COALESCE(h.status, 'proposed')
                                IN ('staging_approved', 'approved')
                           THEN 0 ELSE 1 END,
                      p.created_at DESC,
                      p.proposal_id ASC
                    LIMIT 20
                """), {"prefix": prefix}).mappings().all()
                candidates.extend(dict(row) for row in rows)
        if not candidates:
            continue
        priority = min(
            0 if row["lifecycle_status"] in {"staging_approved", "approved"} else 1
            for row in candidates
        )
        preferred = [
            row for row in candidates
            if (0 if row["lifecycle_status"] in {"staging_approved", "approved"} else 1)
            == priority
        ]
        selected = max(
            preferred,
            key=lambda row: (str(row["created_at"]), str(row["proposal_id"])),
        )
        binding = binding_for_proposal(
            str(selected["proposal_id"]),
            head_sha=head_sha,
            registry=skills,
            lifecycle_status=str(selected["lifecycle_status"]),
        )
        if binding is not None:
            bindings[skill_id] = binding
    return bindings
