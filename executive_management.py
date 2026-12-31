"""Governed executive layer for GeoLink's autonomous institution.

This module turns operator directives and observed capability gaps into auditable
plans and reviewable workforce/skill proposals. It does not execute arbitrary code,
grant credentials, approve spending, or bypass provider/tool approvals.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import math
import re
from typing import Any, Iterable


ORG_CHART = (
    {"role": "chief_executive", "reports_to": None, "scope": "operator intent, priorities, institutional outcomes"},
    {"role": "chief_of_staff", "reports_to": "chief_executive", "scope": "portfolio, dependencies, cadence, decision log"},
    {"role": "research_director", "reports_to": "chief_of_staff", "scope": "evidence, discovery, standards, technical scouting"},
    {"role": "engineering_director", "reports_to": "chief_of_staff", "scope": "architecture, implementation, integration"},
    {"role": "operations_director", "reports_to": "chief_of_staff", "scope": "runtime, storage, reliability, recovery"},
    {"role": "security_governance_director", "reports_to": "chief_of_staff", "scope": "identity, approvals, risk, audit"},
    {"role": "evaluation_director", "reports_to": "chief_of_staff", "scope": "quality, benchmarks, regression, promotion gates"},
    {"role": "specialist_worker", "reports_to": "relevant_director", "scope": "bounded assigned work"},
)


@dataclass(frozen=True)
class InstitutionalPolicy:
    review_interval_hours: int = 6
    max_parallel_work_items: int = 8
    max_retries_per_item: int = 3
    require_evidence_for_completion: bool = True
    require_human_approval_for_new_credentials: bool = True
    require_human_approval_for_paid_spend: bool = True
    require_human_approval_for_production_deployment: bool = True
    require_human_approval_for_new_executable_workers: bool = True
    forbid_direct_main_writes: bool = True

    def __post_init__(self) -> None:
        if not 1 <= self.review_interval_hours <= 168:
            raise ValueError("review_interval_hours must be between 1 and 168")
        if not 1 <= self.max_parallel_work_items <= 64:
            raise ValueError("max_parallel_work_items must be between 1 and 64")
        if not 0 <= self.max_retries_per_item <= 10:
            raise ValueError("max_retries_per_item must be between 0 and 10")


@dataclass(frozen=True)
class CapabilityGap:
    gap_id: str
    domain: str
    symptom: str
    evidence: tuple[str, ...]
    impact: str = "medium"
    blocked_work: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_-]{2,63}", self.gap_id):
            raise ValueError("gap_id is invalid")
        for value in (self.domain, self.symptom, self.impact):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("gap fields must be non-empty")
        if self.impact not in {"low", "medium", "high", "critical"}:
            raise ValueError("impact must be low, medium, high, or critical")
        if not self.evidence or any(not isinstance(x, str) or not x.strip() for x in self.evidence):
            raise ValueError("a capability gap requires concrete evidence")


@dataclass(frozen=True)
class WorkforceProposal:
    proposal_id: str
    role: str
    mission: str
    required_skills: tuple[str, ...]
    acceptance_tests: tuple[str, ...]
    evidence: tuple[str, ...]
    status: str = "proposed"
    requires_human_approval: bool = True


@dataclass(frozen=True)
class SkillEvolutionProposal:
    proposal_id: str
    skill_id: str
    baseline_metrics: dict[str, float]
    candidate_metrics: dict[str, float]
    metric_directions: dict[str, str]
    evidence: tuple[str, ...]
    decision: str
    blockers: tuple[str, ...]
    requires_human_approval: bool = True


@dataclass(frozen=True)
class ExecutiveWorkItem:
    work_id: str
    director: str
    specialist: str
    objective: str
    acceptance_criteria: tuple[str, ...]
    depends_on: tuple[str, ...] = ()
    parallel_group: str = "default"


@dataclass(frozen=True)
class ExecutiveCycle:
    directive: str
    generated_at: str
    work_items: tuple[ExecutiveWorkItem, ...]
    escalations: tuple[str, ...]
    policy: InstitutionalPolicy


class ExecutiveManagementKernel:
    """Deterministic executive coordinator; model outputs remain untrusted proposals."""

    DIRECTOR_BY_DOMAIN = {
        "research": ("research_director", "research_worker"),
        "models": ("research_director", "model_intelligence_worker"),
        "architecture": ("engineering_director", "architecture_worker"),
        "software": ("engineering_director", "coding_worker"),
        "integration": ("engineering_director", "integration_worker"),
        "storage": ("operations_director", "operations_worker"),
        "runtime": ("operations_director", "operations_worker"),
        "connectivity": ("engineering_director", "integration_worker"),
        "security": ("security_governance_director", "security_worker"),
        "evaluation": ("evaluation_director", "testing_worker"),
        "workforce": ("chief_of_staff", "coordination_worker"),
    }

    def __init__(self, policy: InstitutionalPolicy | None = None) -> None:
        self.policy = policy or InstitutionalPolicy()

    @staticmethod
    def organization() -> list[dict[str, Any]]:
        return [dict(role) for role in ORG_CHART]

    def propose_workforce(self, gap: CapabilityGap) -> WorkforceProposal:
        """Propose a new logical specialist; never installs or activates executable code."""
        director, specialist = self.DIRECTOR_BY_DOMAIN.get(
            gap.domain.casefold(), ("chief_of_staff", "coordination_worker")
        )
        proposal_id = f"staff-{gap.gap_id}"
        skills = tuple(dict.fromkeys((gap.domain.casefold(), "evidence_reporting", "secure_tool_use")))
        tests = (
            "unit and regression tests pass",
            "least-privilege and untrusted-input review passes",
            "task routing and approval-gate tests pass",
            "measured evaluation beats the current baseline or documents a justified trade-off",
        )
        mission = (
            f"Create a reviewed logical role for {gap.domain}: {gap.symptom} "
            f"Director={director}; candidate handler={specialist}. "
            "Activation requires human approval, sandbox evaluation, and explicit routing."
        )
        return WorkforceProposal(
            proposal_id=proposal_id, role=f"{gap.domain}_specialist",
            mission=mission, required_skills=skills, acceptance_tests=tests,
            evidence=gap.evidence,
        )

    @staticmethod
    def propose_skill_evolution(
        *,
        proposal_id: str,
        skill_id: str,
        baseline_metrics: dict[str, float],
        candidate_metrics: dict[str, float],
        metric_directions: dict[str, str],
        evidence: Iterable[str],
    ) -> SkillEvolutionProposal:
        """Compare a candidate skill revision using explicit metric semantics."""
        if not re.fullmatch(r"[a-z][a-z0-9_-]{2,79}", proposal_id or ""):
            raise ValueError("proposal_id is invalid")
        if not re.fullmatch(r"[a-z][a-z0-9_-]{1,39}", skill_id or ""):
            raise ValueError("skill_id is invalid")
        if not isinstance(baseline_metrics, dict) or not baseline_metrics:
            raise ValueError("baseline_metrics must be a non-empty mapping")
        if not isinstance(candidate_metrics, dict) or set(candidate_metrics) != set(baseline_metrics):
            raise ValueError("candidate metrics must match baseline metric names")
        if not isinstance(metric_directions, dict) or set(metric_directions) != set(baseline_metrics):
            raise ValueError("every metric requires an explicit direction")
        normalized_baseline: dict[str, float] = {}
        normalized_candidate: dict[str, float] = {}
        blockers: list[str] = []
        improved = False
        for metric, baseline in baseline_metrics.items():
            candidate = candidate_metrics[metric]
            direction = metric_directions[metric]
            if (not isinstance(metric, str) or not metric.strip()
                    or isinstance(baseline, bool) or not isinstance(baseline, (int, float))
                    or isinstance(candidate, bool) or not isinstance(candidate, (int, float))
                    or not math.isfinite(float(baseline)) or not math.isfinite(float(candidate))):
                raise ValueError("metric values must be finite numbers")
            if direction not in {"higher", "lower"}:
                raise ValueError("metric direction must be higher or lower")
            base_value, candidate_value = float(baseline), float(candidate)
            normalized_baseline[metric] = base_value
            normalized_candidate[metric] = candidate_value
            delta = candidate_value - base_value
            if (direction == "higher" and delta < 0) or (direction == "lower" and delta > 0):
                blockers.append(f"regression:{metric}")
            elif delta != 0:
                improved = True
        evidence_items = tuple(item.strip() for item in evidence if isinstance(item, str) and item.strip())
        if not evidence_items:
            blockers.append("reproducible_evidence_required")
        if not improved:
            blockers.append("measurable_improvement_required")
        return SkillEvolutionProposal(
            proposal_id=proposal_id, skill_id=skill_id,
            baseline_metrics=normalized_baseline, candidate_metrics=normalized_candidate,
            metric_directions=dict(metric_directions), evidence=evidence_items,
            decision="eligible_for_review" if not blockers else "blocked",
            blockers=tuple(blockers),
        )

    def plan_cycle(
        self,
        directive: str,
        gaps: Iterable[CapabilityGap] = (),
        *,
        pending_incidents: Iterable[str] = (),
    ) -> ExecutiveCycle:
        if not isinstance(directive, str) or not directive.strip() or len(directive) > 4000:
            raise ValueError("directive must contain 1-4000 characters")
        items: list[ExecutiveWorkItem] = []
        escalations: list[str] = []
        impact_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        observed_gaps = list(gaps)
        # Prioritize by impact before applying the bounded portfolio size. Keep the
        # original order within each severity so the decision is deterministic.
        prioritized_gaps = sorted(
            enumerate(observed_gaps),
            key=lambda pair: (impact_rank[pair[1].impact], pair[0]),
        )
        for _, gap in prioritized_gaps:
            director, specialist = self.DIRECTOR_BY_DOMAIN.get(
                gap.domain.casefold(), ("chief_of_staff", "coordination_worker")
            )
            # Stable IDs must not change merely because another gap appears earlier
            # in a later diagnostic snapshot.
            work_id = f"gap-{gap.gap_id}"
            items.append(ExecutiveWorkItem(
                work_id=work_id, director=director, specialist=specialist,
                objective=f"Investigate and resolve: {gap.symptom}",
                acceptance_criteria=(
                    "root cause supported by observable evidence",
                    "bounded implementation or documented blocker",
                    "regression test and rollback/containment plan",
                    "result and provenance persisted",
                ),
            ))
            if gap.impact in {"high", "critical"}:
                escalations.append(f"{gap.gap_id}: {gap.impact} impact; executive review required")
            if gap.domain.casefold() in {"storage", "connectivity", "security"}:
                escalations.append(f"{gap.gap_id}: changes cross a protected infrastructure boundary")
        for incident in pending_incidents:
            if isinstance(incident, str) and incident.strip():
                escalations.append(f"incident: {incident.strip()[:240]}")
        items = items[: self.policy.max_parallel_work_items]
        return ExecutiveCycle(
            directive=directive.strip(), generated_at=datetime.now(timezone.utc).isoformat(),
            work_items=tuple(items), escalations=tuple(dict.fromkeys(escalations)),
            policy=self.policy,
        )

    def promotion_decision(
        self,
        *,
        proposal_id: str,
        evaluation_passed: bool,
        security_review_passed: bool,
        license_verified: bool,
        authenticated_approver: str | None = None,
    ) -> dict[str, Any]:
        """Return preflight readiness only; this method cannot authenticate an approver.

        Identity-bearing approval is recorded separately by WorkforceLifecycleStore,
        which requires an injected trusted receipt verifier. A caller-supplied string
        must never be interpreted as authenticated identity.
        """
        if not re.fullmatch(r"[a-z][a-z0-9_-]{2,79}", proposal_id or ""):
            raise ValueError("proposal_id is invalid")
        checks = {
            "evaluation_passed": evaluation_passed is True,
            "security_review_passed": security_review_passed is True,
            "license_verified": license_verified is True,
        }
        blockers = [name for name, passed in checks.items() if not passed]
        if self.policy.require_human_approval_for_new_executable_workers:
            blockers.append("trusted_approval_receipt_required")
        return {
            "proposal_id": proposal_id,
            "decision": "eligible_for_review" if not blockers else "blocked",
            "checks": checks,
            "blockers": blockers,
            "approved_by": None,
            "activation_performed": False,
        }

    @staticmethod
    def as_record(cycle: ExecutiveCycle) -> dict[str, Any]:
        return asdict(cycle)
