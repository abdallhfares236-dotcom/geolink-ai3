"""Free-first capability acquisition with evidence-gated substitution.

Discovery results are untrusted proposals. This module classifies access models,
checks evidence completeness, compares reproducible benchmark outcomes, and emits
promotion recommendations; it never activates code, grants credentials, or spends.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
import re
from typing import Iterable


class AccessModel(str, Enum):
    OPEN_SOURCE = "open_source"
    FREE_TIER = "free_tier"
    TRIAL = "trial"
    GRANT = "grant"
    PAID = "paid"
    UNKNOWN = "unknown"


class PromotionStatus(str, Enum):
    REJECTED = "rejected"
    NEEDS_EVIDENCE = "needs_evidence"
    NEEDS_REVIEW = "needs_human_review"
    ELIGIBLE = "eligible_for_governed_promotion"


@dataclass(frozen=True)
class CapabilityCandidate:
    candidate_id: str
    capability: str
    name: str
    access_model: AccessModel
    source_url: str
    terms_url: str | None = None
    license_id: str | None = None
    license_url: str | None = None
    quota_description: str | None = None
    expiry: str | None = None
    self_hostable: bool = False
    security_review_passed: bool = False
    notes: str = ""

    def validate(self) -> None:
        for field_name in ("candidate_id", "capability", "name", "source_url"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} is required")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{1,79}", self.candidate_id):
            raise ValueError("candidate_id has invalid characters or length")
        if not self.source_url.startswith(("https://", "http://")):
            raise ValueError("source_url must be an HTTP(S) URL")
        if self.access_model is AccessModel.OPEN_SOURCE:
            if not self.license_id or not self.license_url:
                raise ValueError("open-source candidates require an identified license and license URL")
        if self.access_model in (AccessModel.FREE_TIER, AccessModel.TRIAL, AccessModel.GRANT):
            if not self.terms_url:
                raise ValueError("hosted free/trial/grant access requires terms_url")
        if self.access_model is AccessModel.TRIAL and not self.expiry:
            raise ValueError("trial access must record its expiry")
        if self.access_model is AccessModel.UNKNOWN:
            raise ValueError("unknown access terms cannot be treated as free")


@dataclass(frozen=True)
class BenchmarkResult:
    candidate_id: str
    protocol_id: str
    dataset_version: str
    quality_score: float
    baseline_quality_score: float
    latency_ms: float | None
    baseline_latency_ms: float | None
    reproducible: bool
    security_passed: bool
    tests_passed: bool
    sample_count: int

    def validate(self) -> None:
        if not self.candidate_id or not self.protocol_id or not self.dataset_version:
            raise ValueError("benchmark identity and dataset version are required")
        for field_name in ("quality_score", "baseline_quality_score"):
            value = getattr(self, field_name)
            if not isinstance(value, (int, float)) or not 0 <= value <= 1:
                raise ValueError(f"{field_name} must be between 0 and 1")
        for field_name in ("latency_ms", "baseline_latency_ms"):
            value = getattr(self, field_name)
            if value is not None and (not isinstance(value, (int, float)) or value <= 0):
                raise ValueError(f"{field_name} must be positive when provided")
        if self.sample_count < 1:
            raise ValueError("sample_count must be positive")


def assess_candidate(candidate: CapabilityCandidate) -> dict:
    """Classify economic reality without conflating free tiers with open source."""
    try:
        candidate.validate()
    except ValueError as exc:
        return {"candidate_id": candidate.candidate_id, "status": "rejected",
                "reason": str(exc), "zero_cost_claim": False}
    labels = {
        AccessModel.OPEN_SOURCE: "self_hostable_open_source" if candidate.self_hostable else "open_source_license_reviewed",
        AccessModel.FREE_TIER: "hosted_free_tier_quota_limited",
        AccessModel.TRIAL: "temporary_trial_not_a_permanent_free_solution",
        AccessModel.GRANT: "conditional_grant_or_credits",
        AccessModel.PAID: "paid",
    }
    return {"candidate_id": candidate.candidate_id, "status": labels[candidate.access_model],
            "zero_cost_claim": False,
            "provider_license_fee_free": candidate.access_model is AccessModel.OPEN_SOURCE and candidate.self_hostable,
            "operating_costs_still_apply": candidate.self_hostable,
            "security_review_passed": candidate.security_review_passed,
            "terms_url": candidate.terms_url, "license_id": candidate.license_id,
            "quota_description": candidate.quota_description, "expiry": candidate.expiry}


def evaluate_substitution(candidate: CapabilityCandidate, benchmark: BenchmarkResult,
                          *, quality_tolerance: float = 0.02) -> dict:
    """Require reproducible, secure, passing evidence and near-baseline quality."""
    candidate.validate()
    benchmark.validate()
    if benchmark.candidate_id != candidate.candidate_id:
        raise ValueError("benchmark candidate_id does not match candidate")
    if not 0 <= quality_tolerance <= 0.25:
        raise ValueError("quality_tolerance must be between 0 and 0.25")
    reasons: list[str] = []
    if not benchmark.reproducible:
        reasons.append("benchmark_not_reproducible")
    if not benchmark.security_passed or not candidate.security_review_passed:
        reasons.append("security_review_not_passed")
    if not benchmark.tests_passed:
        reasons.append("acceptance_tests_failed")
    if benchmark.sample_count < 30:
        reasons.append("insufficient_benchmark_samples")
    if benchmark.quality_score < benchmark.baseline_quality_score - quality_tolerance:
        reasons.append("quality_below_accepted_tolerance")
    if (benchmark.latency_ms is not None and benchmark.baseline_latency_ms is not None
            and benchmark.latency_ms > benchmark.baseline_latency_ms * 1.20):
        reasons.append("latency_regression_exceeds_tolerance")
    if candidate.access_model is AccessModel.TRIAL:
        reasons.append("trial_is_not_a_durable_substitute")
    if candidate.access_model is AccessModel.GRANT:
        reasons.append("grant_requires_expiry_and_continuity_plan")
    if reasons:
        status = PromotionStatus.NEEDS_EVIDENCE if any(
            item in reasons for item in ("benchmark_not_reproducible", "insufficient_benchmark_samples")
        ) else PromotionStatus.REJECTED
    else:
        status = PromotionStatus.NEEDS_REVIEW
        reasons.append("human_governance_approval_required_before_activation")
    return {"candidate_id": candidate.candidate_id, "status": status.value,
            "reasons": reasons, "quality_delta": round(
                benchmark.quality_score - benchmark.baseline_quality_score, 6),
            "latency_ms": benchmark.latency_ms, "protocol_id": benchmark.protocol_id,
            "dataset_version": benchmark.dataset_version, "sample_count": benchmark.sample_count,
            "activation_permitted": False}


def rank_candidates(candidates: Iterable[CapabilityCandidate]) -> list[dict]:
    """Rank by durable free ownership first; never rank unknown/paid as free."""
    priority = {AccessModel.OPEN_SOURCE: 0, AccessModel.GRANT: 1,
                AccessModel.FREE_TIER: 2, AccessModel.TRIAL: 3,
                AccessModel.PAID: 4, AccessModel.UNKNOWN: 5}
    rows = []
    for candidate in candidates:
        assessment = assess_candidate(candidate)
        rows.append((priority[candidate.access_model], candidate.name, assessment))
    return [row[2] for row in sorted(rows, key=lambda row: (row[0], row[1].casefold()))]


def build_acquisition_plan(capability: str, candidates: Iterable[CapabilityCandidate]) -> dict:
    """Return a discovery/evaluation sequence; no candidate is auto-installed."""
    matching = [item for item in candidates if item.capability == capability]
    ranked = rank_candidates(matching)
    return {
        "capability": capability,
        "policy": ["reuse_existing", "self_host_licensed_open_source",
                   "compose_free_tools", "build_missing_component",
                   "consider_paid_only_after_documented_gap_and_approval"],
        "candidates": ranked,
        "next_actions": ["verify_primary_source_and_license",
                         "record_quotas_terms_and_expiry",
                         "run_security_and_supply_chain_review",
                         "benchmark_against_current_baseline",
                         "require_human_approval_before_promotion"],
        "automatic_activation": False,
    }
