"""Code-reviewed bindings from executive workforce proposals to trusted skills.

Proposal text is never executable. Only exact, code-defined proposal prefixes
may bind an existing built-in skill to the lifecycle/readiness gate.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import re
from pathlib import Path
from typing import Any

from sqlalchemy import inspect, text

from agent_capability_framework import SkillRegistry


# The executive proposal IDs are evidence-derived, hash-suffixed identifiers.
# Their prefixes map only to existing trusted skills already shipped in code.
PROPOSAL_PREFIX_TO_SKILL_ID = {
    "staff-observed-queue-failed_tasks-": "coordination",
    "staff-observed-runtime-telemetry_gaps-": "coordination",
}

# Only changes to these runtime, policy, migration and candidate-test files
# invalidate the staging identity. Unrelated docs and operational notes do not.
WORKER_CODE_FINGERPRINT_PATHS = (
    "worker_service.py",
    "worker_runtime.py",
    "executive_management.py",
    "agent_capability_framework.py",
    "workforce_runtime_gate.py",
    "postgres_workforce_readiness.py",
    "postgres_agent_evaluation_ledger.py",
    "agent_evaluation.py",
    "postgres_workforce_staging_evidence.py",
    "workforce_lifecycle.py",
    "postgres_provider_approval_store.py",
    "postgres_task_queue.py",
    "workforce_worker_bindings.py",
    "scripts/record_workforce_staging_evidence.py",
    "scripts/finalize_workforce_staging_evaluation.py",
    "scripts/record_workforce_decision.py",
    ".github/workflows/free-model-cloud-worker.yml",
    ".github/workflows/executive-supervisor.yml",
    ".github/workflows/workforce-staging-evidence.yml",
    ".github/workflows/workforce-staging-evaluation-finalizer.yml",
    ".github/workflows/workforce-approval.yml",
    "migrations/20261222_provider_approval_task_id_128.sql",
    "migrations/20261223_executive_management.sql",
    "migrations/20270101_agent_evaluation_evidence.sql",
    "migrations/20270102_workforce_staging_evidence.sql",
    "test_agent_capability_framework.py",
    "test_executive_management.py",
    "test_executive_management_store.py",
    "test_workforce_lifecycle.py",
    "test_workforce_worker_bindings.py",
    "test_workforce_approval_evaluation_gate.py",
    "test_workforce_staging_evaluation_finalizer.py",
    "test_postgres_workforce_readiness_adapters.py",
    "test_worker_service.py",
    "test_worker_runtime.py",
    "test_sandbox_runtime.py",
    "test_postgres_worker_presence.py",
    "tests/test_workforce_runtime_gate.py",
    "tests/test_workforce_staging_evidence.py",
    "tests/test_learning_ledger_migration_workflow.py",
)


def worker_code_fingerprint(repo_root: str | Path | None = None) -> str:
    root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parent
    digest = sha256()
    for relative in WORKER_CODE_FINGERPRINT_PATHS:
        path = root / relative
        if not path.is_file():
            raise WorkforceWorkerBindingError(
                f"worker staging fingerprint input is missing: {relative}"
            )
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


class WorkforceWorkerBindingError(RuntimeError):
    """Raised when the trusted proposal-to-skill registry cannot be resolved."""


@dataclass(frozen=True)
class WorkforceWorkerBinding:
    proposal_id: str
    skill_id: str
    base_worker_id: str
    worker_id: str
    lifecycle_status: str
    worker_code_fingerprint: str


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
    code_fingerprint: str,
    registry: SkillRegistry | None = None,
    lifecycle_status: str = "proposed",
) -> WorkforceWorkerBinding | None:
    skill_id = skill_id_for_proposal(proposal_id)
    if skill_id is None:
        return None
    if not isinstance(code_fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", code_fingerprint):
        raise WorkforceWorkerBindingError("a complete worker code fingerprint is required")
    skills = registry or SkillRegistry()
    skill = skills.get(skill_id)
    if skill is None:
        raise WorkforceWorkerBindingError(
            f"trusted skill {skill_id!r} is not registered"
        )
    suffix = sha256(f"{proposal_id}:{code_fingerprint}".encode("utf-8")).hexdigest()[:10]
    return WorkforceWorkerBinding(
        proposal_id=proposal_id,
        skill_id=skill_id,
        base_worker_id=skill.worker_id,
        worker_id=f"{skill.worker_id}--{suffix}",
        lifecycle_status=lifecycle_status,
        worker_code_fingerprint=code_fingerprint,
    )


def resolve_active_proposal_bindings(
    engine: Any,
    *,
    code_fingerprint: str,
    registry: SkillRegistry | None = None,
) -> dict[str, WorkforceWorkerBinding]:
    """Resolve one non-rejected proposal per skill; prefer human-staged proposals."""
    skills = registry or SkillRegistry()
    # Proposal-bound specialists are optional. If the guarded workforce schema
    # is not installed in this database, omit those routes rather than taking
    # down otherwise safe, unbound worker startup. This is fail-closed: no
    # proposal-derived worker can be registered without both authoritative tables.
    schema = inspect(engine)
    if not (
        schema.has_table("geolink_workforce_proposals")
        and schema.has_table("geolink_workforce_lifecycle_heads")
    ):
        return {}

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
            code_fingerprint=code_fingerprint,
            registry=skills,
            lifecycle_status=str(selected["lifecycle_status"]),
        )
        if binding is not None:
            bindings[skill_id] = binding
    return bindings
