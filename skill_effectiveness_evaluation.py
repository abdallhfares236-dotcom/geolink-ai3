"""Paired, evidence-gated evaluation of skill revisions.

Evaluates supplied benchmark observations only. It does not execute skills,
run benchmark cases, modify the skill registry, or approve/promote a revision.
Only verified non-mock observations from identical cases are eligible.
"""
from __future__ import annotations
import math
import re
from statistics import fmean
from typing import Any, Iterable
from agent_evaluation import wilson_lower_bound

_ALLOWED_SOURCES = frozenset({"production_task", "unit_test", "integration_test", "human_review", "signed_benchmark"})
_SHA256 = re.compile(r"^[a-f0-9]{64}$")


def _required_text(value: Any, field: str, *, limit: int = 240) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{field} must be a non-empty bounded string")
    return value.strip()


def _validate_runs(runs: Iterable[dict[str, Any]], label: str) -> dict[str, dict[str, Any]]:
    if isinstance(runs, (str, bytes, dict)) or not isinstance(runs, Iterable):
        raise TypeError(f"{label}_runs must be an iterable of benchmark observations")
    normalized: dict[str, dict[str, Any]] = {}
    for item in runs:
        if not isinstance(item, dict):
            raise ValueError(f"{label} observations must be objects")
        case_id = _required_text(item.get("case_id"), "case_id")
        if case_id in normalized:
            raise ValueError(f"duplicate {label} case_id")
        score = item.get("score")
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise ValueError("benchmark score must be numeric")
        if not math.isfinite(float(score)) or not 0.0 <= float(score) <= 1.0:
            raise ValueError("benchmark score must be finite and between 0 and 1")
        passed, verified = item.get("passed"), item.get("verified")
        if not isinstance(passed, bool) or not isinstance(verified, bool):
            raise ValueError("passed and verified must be booleans")
        if not verified:
            raise ValueError("unverified observations cannot support skill effectiveness claims")
        source = _required_text(item.get("source"), "source", limit=40).lower()
        if source not in _ALLOWED_SOURCES:
            raise ValueError("mock or unsupported evidence source cannot support skill effectiveness")
        normalized[case_id] = {
            "case_id": case_id, "score": float(score), "passed": passed,
            "source": source, "evidence_ref": _required_text(item.get("evidence_ref"), "evidence_ref"),
        }
    return normalized


def evaluate_skill_revision(
    *, benchmark_id: str, baseline_revision: str, candidate_revision: str,
    baseline_fingerprint: str, candidate_fingerprint: str,
    baseline_runs: Iterable[dict[str, Any]], candidate_runs: Iterable[dict[str, Any]],
    minimum_pairs: int = 8, minimum_win_rate_lower_bound: float = 0.5,
    minimum_mean_score_delta: float = 0.02,
) -> dict[str, Any]:
    """Compare revisions on identical verified cases; output is advisory, never activating."""
    benchmark_id = _required_text(benchmark_id, "benchmark_id")
    baseline_revision = _required_text(baseline_revision, "baseline_revision", limit=80)
    candidate_revision = _required_text(candidate_revision, "candidate_revision", limit=80)
    if baseline_revision == candidate_revision:
        raise ValueError("baseline and candidate revisions must differ")
    for value, field in ((baseline_fingerprint, "baseline_fingerprint"),
                         (candidate_fingerprint, "candidate_fingerprint")):
        if not isinstance(value, str) or not _SHA256.fullmatch(value):
            raise ValueError(f"{field} must be a lowercase SHA-256 digest")
    if baseline_fingerprint == candidate_fingerprint:
        raise ValueError("candidate fingerprint must differ from baseline fingerprint")
    if isinstance(minimum_pairs, bool) or not isinstance(minimum_pairs, int) or minimum_pairs < 1:
        raise ValueError("minimum_pairs must be a positive integer")
    for value, field in ((minimum_win_rate_lower_bound, "minimum_win_rate_lower_bound"),
                         (minimum_mean_score_delta, "minimum_mean_score_delta")):
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value)) or not 0.0 <= float(value) <= 1.0):
            raise ValueError(f"{field} must be between 0 and 1")

    baseline = _validate_runs(baseline_runs, "baseline")
    candidate = _validate_runs(candidate_runs, "candidate")
    if set(baseline) != set(candidate):
        raise ValueError("baseline and candidate must contain identical benchmark case_ids")
    if not baseline:
        raise ValueError("at least one paired benchmark case is required")

    deltas = [candidate[key]["score"] - baseline[key]["score"] for key in sorted(baseline)]
    # A score gain cannot compensate for a regression in pass/fail outcomes.
    pass_regressions = sum(
        baseline[key]["passed"] and not candidate[key]["passed"] for key in baseline
    )
    pass_improvements = sum(
        candidate[key]["passed"] and not baseline[key]["passed"] for key in baseline
    )
    wins = sum(
        candidate[key]["passed"] and not baseline[key]["passed"]
        or candidate[key]["passed"] == baseline[key]["passed"] and delta > 0
        for key, delta in zip(sorted(baseline), deltas)
    )
    losses = sum(
        baseline[key]["passed"] and not candidate[key]["passed"]
        or candidate[key]["passed"] == baseline[key]["passed"] and delta < 0
        for key, delta in zip(sorted(baseline), deltas)
    )
    ties = len(deltas) - wins - losses
    decisive = wins + losses
    lower_bound = wilson_lower_bound(wins, decisive)
    mean_delta = fmean(deltas)
    enough_pairs = len(deltas) >= minimum_pairs
    improved = (enough_pairs and decisive > 0 and pass_regressions == 0
                and lower_bound >= float(minimum_win_rate_lower_bound)
                and mean_delta >= float(minimum_mean_score_delta))
    return {
        "status": "candidate_improved" if improved else (
            "insufficient_evidence" if not enough_pairs else "no_measured_improvement"),
        "benchmark_id": benchmark_id, "baseline_revision": baseline_revision,
        "candidate_revision": candidate_revision,
        "baseline_fingerprint": baseline_fingerprint,
        "candidate_fingerprint": candidate_fingerprint,
        "paired_cases": len(deltas),
        "candidate_wins": wins, "baseline_wins": losses, "ties": ties,
        "candidate_passes": sum(item["passed"] for item in candidate.values()),
        "baseline_passes": sum(item["passed"] for item in baseline.values()),
        "pass_improvements": pass_improvements, "pass_regressions": pass_regressions,
        "decisive_pairs": decisive, "candidate_win_rate": round(wins / decisive, 6) if decisive else 0.0,
        "candidate_win_rate_wilson_lower_bound_95": lower_bound,
        "mean_score_delta": round(mean_delta, 6),
        "baseline_evidence_refs": [baseline[key]["evidence_ref"] for key in sorted(baseline)],
        "candidate_evidence_refs": [candidate[key]["evidence_ref"] for key in sorted(candidate)],
        "skill_modified": False, "automatic_promotion": False,
        "worker_permissions_changed": False, "human_review_required": True,
        "benchmark_execution_performed": False,
    }
