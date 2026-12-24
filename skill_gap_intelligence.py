"""Evidence-led, non-activating skill-gap detection from worker execution telemetry.

Observed execution outcomes are operational signals, not verified promotion evidence.
This module may recommend a benchmark or training investigation; it never changes skills,
worker permissions, provider approvals, or runtime behavior.
"""
from __future__ import annotations

import math
from typing import Any, Iterable

from agent_capability_framework import SkillRegistry
from skill_effectiveness_evaluation import evaluate_skill_revision


def detect_skill_gaps(
    reports: Iterable[dict[str, Any]],
    *,
    registry: SkillRegistry | None = None,
    minimum_samples: int = 5,
    success_threshold: float = 0.75,
) -> dict[str, Any]:
    """Return deterministic, reviewable skill-gap proposals from observed outcomes.

    Reports must use the AgentEvaluationLedger.report() shape. Small samples,
    unmapped workers, and healthy workers are deliberately not turned into gaps.
    """
    if isinstance(minimum_samples, bool) or not isinstance(minimum_samples, int) or minimum_samples < 1:
        raise ValueError("minimum_samples must be a positive integer")
    if (
        isinstance(success_threshold, bool)
        or not isinstance(success_threshold, (int, float))
        or not math.isfinite(float(success_threshold))
        or not 0.0 <= float(success_threshold) <= 1.0
    ):
        raise ValueError("success_threshold must be between 0 and 1")
    if isinstance(reports, (str, bytes, dict)) or not isinstance(reports, Iterable):
        raise TypeError("reports must be an iterable of evaluation report objects")

    catalog = registry or SkillRegistry()
    skill_by_worker = {
        item["worker_id"]: item
        for item in catalog.list_skills()
    }
    recommendations: list[dict[str, Any]] = []
    insufficient_data: list[str] = []
    unmapped_workers: list[str] = []
    analyzed: set[str] = set()

    for report in reports:
        if not isinstance(report, dict):
            raise ValueError("each evaluation report must be an object")
        agent_id = report.get("agent_id")
        samples = report.get("observed_execution_samples")
        successes = report.get("observed_execution_successes")
        failures = report.get("observed_execution_failures")
        rate = report.get("observed_execution_success_rate")
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ValueError("evaluation report agent_id is required")
        agent_id = agent_id.strip()
        if agent_id in analyzed:
            raise ValueError("duplicate evaluation report for agent_id")
        analyzed.add(agent_id)
        if any(isinstance(value, bool) or not isinstance(value, int) for value in (samples, successes, failures)):
            raise ValueError("execution sample counts must be integers")
        if samples < 0 or successes < 0 or failures < 0 or successes + failures != samples:
            raise ValueError("execution sample counts are inconsistent")
        if samples == 0:
            if rate is not None:
                raise ValueError("success rate must be null when there are no samples")
            insufficient_data.append(agent_id)
            continue
        if (
            isinstance(rate, bool)
            or not isinstance(rate, (int, float))
            or not math.isfinite(float(rate))
            or not 0.0 <= float(rate) <= 1.0
            or abs(float(rate) - (successes / samples)) > 0.00001
        ):
            raise ValueError("execution success rate is inconsistent with sample counts")
        if samples < minimum_samples:
            insufficient_data.append(agent_id)
            continue
        skill = skill_by_worker.get(agent_id)
        if skill is None:
            unmapped_workers.append(agent_id)
            continue
        if float(rate) >= float(success_threshold):
            continue

        recommendations.append({
            "worker_id": agent_id,
            "skill_id": skill["skill_id"],
            "skill_name": skill["name"],
            "observed_samples": samples,
            "observed_successes": successes,
            "observed_failures": failures,
            "observed_success_rate": round(float(rate), 6),
            "severity": "high" if float(rate) < 0.40 else "medium",
            "signal_class": "unverified_operational_telemetry",
            "recommended_action": "design_and_run_controlled_skill_benchmark",
            "requires_independent_benchmark": True,
            "requires_human_review": True,
            "skill_modified": False,
            "worker_permissions_changed": False,
        })

    recommendations.sort(key=lambda item: (item["observed_success_rate"], item["worker_id"]))
    return {
        "status": "analyzed",
        "analyzed_agents": len(analyzed),
        "recommendation_count": len(recommendations),
        "insufficient_data_agents": sorted(insufficient_data),
        "unmapped_workers": sorted(unmapped_workers),
        "recommendations": recommendations,
        "automatic_training_performed": False,
        "automatic_skill_promotion_performed": False,
        "worker_activation_performed": False,
    }


def evaluate_skill_gap_candidate(
    proposal: dict[str, Any],
    *,
    benchmark_id: str,
    baseline_revision: str,
    candidate_revision: str,
    baseline_fingerprint: str,
    candidate_fingerprint: str,
    baseline_runs: Iterable[dict[str, Any]],
    candidate_runs: Iterable[dict[str, Any]],
    minimum_pairs: int = 8,
) -> dict[str, Any]:
    """Evaluate a reviewed skill-gap proposal without activating or changing it."""
    if not isinstance(proposal, dict):
        raise TypeError("proposal must be an object")
    worker_id = proposal.get("worker_id")
    skill_id = proposal.get("skill_id")
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("proposal worker_id is required")
    if not isinstance(skill_id, str) or not skill_id.strip():
        raise ValueError("proposal skill_id is required")
    if proposal.get("requires_independent_benchmark") is not True:
        raise ValueError("proposal must require an independent benchmark")
    if proposal.get("skill_modified") is not False or proposal.get("worker_permissions_changed") is not False:
        raise ValueError("proposal must remain non-activating")
    evaluation = evaluate_skill_revision(
        benchmark_id=benchmark_id,
        baseline_revision=baseline_revision,
        candidate_revision=candidate_revision,
        baseline_fingerprint=baseline_fingerprint,
        candidate_fingerprint=candidate_fingerprint,
        baseline_runs=baseline_runs,
        candidate_runs=candidate_runs,
        minimum_pairs=minimum_pairs,
    )
    return {
        "worker_id": worker_id.strip(),
        "skill_id": skill_id.strip(),
        "proposal_signal_class": proposal.get("signal_class"),
        "evaluation": evaluation,
        "proposal_remains_non_activating": True,
        "human_review_required": True,
    }



def evaluate_signed_skill_gap_candidate(
    proposal: dict[str, Any],
    *,
    evidence_store: Any,
    expected_signing_key_id: str,
    benchmark_id: str,
    benchmark_version: str,
    baseline_revision: str,
    candidate_revision: str,
    baseline_fingerprint: str,
    candidate_fingerprint: str,
    minimum_pairs: int = 8,
) -> dict[str, Any]:
    """Evaluate a skill-gap proposal only from PostgreSQL's signature-verifying read path.

    Operational telemetry can identify a suspected gap, but cannot qualify a
    candidate revision. This bridge requires signed benchmark provenance and
    preserves the existing human-review/non-activation boundary.
    """
    if not isinstance(proposal, dict):
        raise TypeError("proposal must be an object")
    worker_id = proposal.get("worker_id")
    skill_id = proposal.get("skill_id")
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("proposal worker_id is required")
    if not isinstance(skill_id, str) or not skill_id.strip():
        raise ValueError("proposal skill_id is required")
    if proposal.get("requires_independent_benchmark") is not True:
        raise ValueError("proposal must require an independent benchmark")
    if proposal.get("skill_modified") is not False or proposal.get("worker_permissions_changed") is not False:
        raise ValueError("proposal must remain non-activating")

    from signed_skill_evidence_evaluation_bridge import evaluate_postgres_signed_skill_revisions

    evaluation = evaluate_postgres_signed_skill_revisions(
        evidence_store=evidence_store,
        expected_signing_key_id=expected_signing_key_id,
        benchmark_id=benchmark_id,
        benchmark_version=benchmark_version,
        baseline_revision=baseline_revision,
        candidate_revision=candidate_revision,
        baseline_fingerprint=baseline_fingerprint,
        candidate_fingerprint=candidate_fingerprint,
        minimum_pairs=minimum_pairs,
    )
    return {
        "worker_id": worker_id.strip(),
        "skill_id": skill_id.strip(),
        "proposal_signal_class": proposal.get("signal_class"),
        "evaluation": evaluation,
        "evidence_source": "postgresql_signed_benchmark",
        "proposal_remains_non_activating": True,
        "human_review_required": True,
        "automatic_training_performed": False,
        "automatic_skill_promotion_performed": False,
    }


def evaluate_and_record_signed_skill_gap_candidate(
    proposal: dict[str, Any],
    *,
    evaluation_id: str,
    evidence_store: Any,
    evaluation_store: Any,
    expected_signing_key_id: str,
    benchmark_id: str,
    benchmark_version: str,
    baseline_revision: str,
    candidate_revision: str,
    baseline_fingerprint: str,
    candidate_fingerprint: str,
    minimum_pairs: int = 8,
) -> dict[str, Any]:
    """Evaluate from signed PostgreSQL evidence and append the advisory result.

    The evaluation store is an append-only persistence boundary. Persistence
    does not imply skill activation, worker dispatch, or candidate promotion.
    """
    if not isinstance(evaluation_id, str) or not evaluation_id.strip() or len(evaluation_id) > 200:
        raise ValueError("evaluation_id must be a non-empty bounded string")
    recorder = getattr(evaluation_store, "record", None)
    if not callable(recorder):
        raise TypeError("evaluation_store must expose an append-only record method")
    result = evaluate_signed_skill_gap_candidate(
        proposal,
        evidence_store=evidence_store,
        expected_signing_key_id=expected_signing_key_id,
        benchmark_id=benchmark_id,
        benchmark_version=benchmark_version,
        baseline_revision=baseline_revision,
        candidate_revision=candidate_revision,
        baseline_fingerprint=baseline_fingerprint,
        candidate_fingerprint=candidate_fingerprint,
        minimum_pairs=minimum_pairs,
    )
    persistence = recorder(evaluation_id=evaluation_id.strip(), evaluation=result["evaluation"])
    if not isinstance(persistence, dict) or persistence.get("evaluation_id") != evaluation_id.strip():
        raise RuntimeError("evaluation store returned an invalid persistence receipt")
    return {
        **result,
        "persistence": persistence,
        "durably_recorded": True,
        "activation_performed": False,
    }


def evaluate_persist_and_request_skill_review(
    proposal: dict[str, Any],
    *,
    evaluation_id: str,
    evidence_store: Any,
    evaluation_store: Any,
    approval_service: Any,
    expected_signing_key_id: str,
    benchmark_id: str,
    benchmark_version: str,
    baseline_revision: str,
    candidate_revision: str,
    baseline_fingerprint: str,
    candidate_fingerprint: str,
    minimum_pairs: int = 8,
    review_ttl_seconds: int = 86400,
) -> dict[str, Any]:
    """Run the governed skill-gap pipeline through durable human review.

    This composes signature-verified evidence, paired evaluation, append-only
    persistence, and a digest-bound approval request. It never activates skills.
    """
    result = evaluate_and_record_signed_skill_gap_candidate(
        proposal,
        evaluation_id=evaluation_id,
        evidence_store=evidence_store,
        evaluation_store=evaluation_store,
        expected_signing_key_id=expected_signing_key_id,
        benchmark_id=benchmark_id,
        benchmark_version=benchmark_version,
        baseline_revision=baseline_revision,
        candidate_revision=candidate_revision,
        baseline_fingerprint=baseline_fingerprint,
        candidate_fingerprint=candidate_fingerprint,
        minimum_pairs=minimum_pairs,
    )
    from skill_effectiveness_review import request_skill_effectiveness_review

    review = request_skill_effectiveness_review(
        evaluation_store,
        approval_service,
        evaluation_id=evaluation_id,
        ttl_seconds=review_ttl_seconds,
    )
    return {
        **result,
        "human_review": review,
        "review_request_created": review.get("status") == "pending",
        "activation_performed": False,
        "worker_dispatch_performed": False,
        "provider_approval_changed": False,
    }
