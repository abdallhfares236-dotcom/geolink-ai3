"""Paired, fail-closed benchmark scoring for controlled skill revisions.

This module scores runner-produced observations for the same task set. It does
not execute skill code, attest runner identity, mutate skills, or approve promotion.
All outcomes remain unverified until an independent reviewer validates provenance.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
from typing import Any, Iterable


@dataclass(frozen=True)
class BenchmarkPolicy:
    minimum_samples: int = 5
    minimum_quality_gain: float = 0.03
    maximum_success_rate_regression: float = 0.0
    maximum_latency_regression_ratio: float = 1.20
    maximum_cost_regression_ratio: float = 1.20

    def __post_init__(self) -> None:
        if isinstance(self.minimum_samples, bool) or not isinstance(self.minimum_samples, int) or self.minimum_samples < 1:
            raise ValueError("minimum_samples must be a positive integer")
        for name in (
            "minimum_quality_gain",
            "maximum_success_rate_regression",
            "maximum_latency_regression_ratio",
            "maximum_cost_regression_ratio",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise ValueError(f"{name} must be finite")
            if name.endswith("_ratio"):
                if value < 1.0:
                    raise ValueError(f"{name} must be at least 1.0")
            elif value < 0.0 or (name in {"maximum_success_rate_regression", "minimum_quality_gain"} and value > 1.0):
                raise ValueError(f"{name} is outside its valid range")


_REQUIRED_FIELDS = frozenset({
    "benchmark_id", "benchmark_version", "task_id", "skill_revision",
    "passed", "quality_score", "duration_ms", "cost_usd", "security_passed",
    "runner_id", "run_id", "evidence_ref",
})


def _finite_number(value: Any, name: str, *, minimum: float = 0.0, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be numeric")
    number = float(value)
    if not math.isfinite(number) or number < minimum or (maximum is not None and number > maximum):
        raise ValueError(f"{name} is outside its valid range")
    return number


def _normalize_observations(
    observations: Iterable[dict[str, Any]],
    *,
    expected_revision: str,
) -> dict[str, dict[str, Any]]:
    if isinstance(observations, (str, bytes, dict)) or not isinstance(observations, Iterable):
        raise TypeError("observations must be an iterable of benchmark records")
    normalized: dict[str, dict[str, Any]] = {}
    suite_identity: tuple[str, str] | None = None
    for item in observations:
        if not isinstance(item, dict):
            raise ValueError("each benchmark record must be an object")
        missing = _REQUIRED_FIELDS - set(item)
        if missing:
            raise ValueError(f"benchmark record is missing fields: {', '.join(sorted(missing))}")
        for field in ("benchmark_id", "benchmark_version", "task_id", "skill_revision"):
            if not isinstance(item[field], str):
                raise ValueError(f"{field} must be a string")
        benchmark_id = item["benchmark_id"].strip()
        benchmark_version = item["benchmark_version"].strip()
        task_id = item["task_id"].strip()
        revision = item["skill_revision"].strip()
        if not benchmark_id or not benchmark_version or not task_id or not revision:
            raise ValueError("benchmark identity fields must be non-empty")
        if revision != expected_revision:
            raise ValueError("benchmark record skill_revision does not match requested revision")
        identity = (benchmark_id, benchmark_version)
        if suite_identity is None:
            suite_identity = identity
        elif identity != suite_identity:
            raise ValueError("all records in a run must use one benchmark suite and version")
        if task_id in normalized:
            raise ValueError(f"duplicate task_id: {task_id}")
        if not isinstance(item["passed"], bool) or not isinstance(item["security_passed"], bool):
            raise ValueError("passed and security_passed must be booleans")
        # Keep only the declared schema; never carry arbitrary runner metadata into evidence.
        record = {field: item[field] for field in _REQUIRED_FIELDS}
        record["benchmark_id"] = benchmark_id
        record["benchmark_version"] = benchmark_version
        record["task_id"] = task_id
        record["skill_revision"] = revision
        record["quality_score"] = _finite_number(item["quality_score"], "quality_score", maximum=1.0)
        record["duration_ms"] = _finite_number(item["duration_ms"], "duration_ms", minimum=0.000001)
        record["cost_usd"] = _finite_number(item["cost_usd"], "cost_usd")
        for field in ("runner_id", "run_id", "evidence_ref"):
            if not isinstance(item[field], str) or not item[field].strip():
                raise ValueError(f"{field} must be a non-empty string")
        normalized[task_id] = record
    return normalized


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(percentile * len(ordered)))
    return ordered[rank - 1]


def _summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    count = len(records)
    return {
        "samples": count,
        "success_rate": round(sum(1 for row in records if row["passed"]) / count, 6) if count else 0.0,
        "mean_quality": round(sum(row["quality_score"] for row in records) / count, 6) if count else 0.0,
        "p95_duration_ms": round(_percentile([row["duration_ms"] for row in records], 0.95), 3),
        "mean_cost_usd": round(sum(row["cost_usd"] for row in records) / count, 8) if count else 0.0,
        "security_failures": sum(1 for row in records if not row["security_passed"]),
    }


def evaluate_paired_benchmark(
    baseline_observations: Iterable[dict[str, Any]],
    candidate_observations: Iterable[dict[str, Any]],
    *,
    baseline_revision: str,
    candidate_revision: str,
    policy: BenchmarkPolicy | None = None,
) -> dict[str, Any]:
    """Compare two skill revisions on exactly the same benchmark task set.

    The result is a review recommendation only. Runner output is not cryptographically
    attested here and is never promoted to verified evidence by this function.
    """
    baseline_revision = str(baseline_revision or "").strip()
    candidate_revision = str(candidate_revision or "").strip()
    if not baseline_revision or not candidate_revision or baseline_revision == candidate_revision:
        raise ValueError("baseline_revision and candidate_revision must be distinct non-empty values")
    selected_policy = policy or BenchmarkPolicy()
    baseline = _normalize_observations(baseline_observations, expected_revision=baseline_revision)
    candidate = _normalize_observations(candidate_observations, expected_revision=candidate_revision)
    if not baseline or not candidate:
        raise ValueError("baseline and candidate observations are required")
    baseline_suite = {(row["benchmark_id"], row["benchmark_version"]) for row in baseline.values()}
    candidate_suite = {(row["benchmark_id"], row["benchmark_version"]) for row in candidate.values()}
    if len(baseline_suite) != 1 or baseline_suite != candidate_suite:
        raise ValueError("baseline and candidate must use the same benchmark suite and version")
    if set(baseline) != set(candidate):
        raise ValueError("baseline and candidate must contain exactly the same task IDs")
    if len(baseline) < selected_policy.minimum_samples:
        return {
            "status": "insufficient_evidence",
            "eligible_for_human_review": False,
            "automatic_promotion": False,
            "verification_status": "unverified_runner_output",
            "reasons": [f"requires at least {selected_policy.minimum_samples} paired benchmark samples"],
            "baseline_revision": baseline_revision,
            "candidate_revision": candidate_revision,
            "paired_samples": len(baseline),
            "policy": asdict(selected_policy),
        }

    ordered_ids = sorted(baseline)
    before = [baseline[key] for key in ordered_ids]
    after = [candidate[key] for key in ordered_ids]
    base_summary = _summary(before)
    candidate_summary = _summary(after)
    quality_gain = round(candidate_summary["mean_quality"] - base_summary["mean_quality"], 6)
    success_delta = round(candidate_summary["success_rate"] - base_summary["success_rate"], 6)
    latency_ratio = (
        candidate_summary["p95_duration_ms"] / base_summary["p95_duration_ms"]
        if base_summary["p95_duration_ms"] > 0 else 1.0
    )
    cost_ratio = (
        candidate_summary["mean_cost_usd"] / base_summary["mean_cost_usd"]
        if base_summary["mean_cost_usd"] > 0 else (1.0 if candidate_summary["mean_cost_usd"] == 0 else math.inf)
    )
    checks = {
        "minimum_quality_gain_met": quality_gain >= selected_policy.minimum_quality_gain,
        "success_rate_non_regression": success_delta >= -selected_policy.maximum_success_rate_regression,
        "security_gate_passed": candidate_summary["security_failures"] == 0,
        "latency_budget_met": latency_ratio <= selected_policy.maximum_latency_regression_ratio,
        "cost_budget_met": cost_ratio <= selected_policy.maximum_cost_regression_ratio,
    }
    reasons = [name for name, passed in checks.items() if not passed]
    evidence_material = {
        "baseline_revision": baseline_revision,
        "candidate_revision": candidate_revision,
        "baseline": before,
        "candidate": after,
        "policy": asdict(selected_policy),
        "checks": checks,
    }
    evidence_digest = hashlib.sha256(
        json.dumps(evidence_material, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()
    return {
        "status": "eligible_for_human_review" if not reasons else "not_eligible",
        "eligible_for_human_review": not reasons,
        "automatic_promotion": False,
        "skill_mutated": False,
        "worker_permissions_changed": False,
        "verification_status": "unverified_runner_output",
        "baseline_revision": baseline_revision,
        "candidate_revision": candidate_revision,
        "paired_samples": len(ordered_ids),
        "baseline": base_summary,
        "candidate": candidate_summary,
        "deltas": {
            "mean_quality": quality_gain,
            "success_rate": success_delta,
            "p95_latency_ratio": round(latency_ratio, 6),
            "mean_cost_ratio": round(cost_ratio, 6) if math.isfinite(cost_ratio) else "infinite",
        },
        "checks": checks,
        "reasons": reasons,
        "evidence_digest": evidence_digest,
        "policy": asdict(selected_policy),
    }
