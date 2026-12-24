"""Bridge cryptographically verified benchmark observations into skill evaluation.

The loader is a trusted boundary: it must verify Ed25519 signatures and persisted
record integrity before returning observations. This module validates the returned
identity and shape, but deliberately does not claim to verify signatures itself.
"""
from __future__ import annotations

from typing import Any, Callable

from skill_effectiveness_evaluation import evaluate_skill_revision


VerifiedObservationLoader = Callable[..., list[dict[str, Any]]]


def evaluate_signed_skill_revision(
    *,
    load_verified_observations: VerifiedObservationLoader,
    expected_signing_key_id: str,
    benchmark_id: str,
    benchmark_version: str,
    baseline_revision: str,
    candidate_revision: str,
    baseline_fingerprint: str,
    candidate_fingerprint: str,
    minimum_pairs: int = 8,
    minimum_win_rate_lower_bound: float = 0.5,
    minimum_mean_score_delta: float = 0.02,
) -> dict[str, Any]:
    """Evaluate revisions using observations returned by a trusted signature-checking loader."""
    if not callable(load_verified_observations):
        raise TypeError("load_verified_observations must be a trusted callable")
    for value, name in (
        (expected_signing_key_id, "expected_signing_key_id"),
        (benchmark_id, "benchmark_id"),
        (benchmark_version, "benchmark_version"),
    ):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")

    def load(revision: str) -> list[dict[str, Any]]:
        rows = load_verified_observations(
            benchmark_id=benchmark_id,
            benchmark_version=benchmark_version,
            skill_revision=revision,
        )
        if not isinstance(rows, list) or not rows:
            raise ValueError("trusted evidence loader must return a non-empty list")
        expected_fingerprint = (
            baseline_fingerprint if revision == baseline_revision else candidate_fingerprint
        )
        converted: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("verified benchmark observations must be objects")
            if row.get("signature_verified") is not True:
                raise PermissionError("benchmark observation lacks verified signature provenance")
            if row.get("signing_key_id") != expected_signing_key_id:
                raise PermissionError("benchmark observation uses an untrusted signing key")
            if row.get("benchmark_id") != benchmark_id:
                raise ValueError("benchmark observation ID does not match requested suite")
            if row.get("benchmark_version") != benchmark_version:
                raise ValueError("benchmark observation version does not match requested suite")
            if row.get("skill_revision") != revision:
                raise ValueError("benchmark observation revision does not match requested revision")
            if row.get("skill_content_sha256") != expected_fingerprint:
                raise PermissionError("signed benchmark evidence skill content fingerprint does not match requested revision")
            converted.append({
                "case_id": row.get("task_id"),
                "score": row.get("quality_score"),
                "passed": row.get("passed"),
                "verified": True,
                "source": "signed_benchmark",
                "evidence_ref": row.get("evidence_ref"),
            })
        return converted

    baseline = load(baseline_revision)
    candidate = load(candidate_revision)
    report = evaluate_skill_revision(
        benchmark_id=benchmark_id,
        baseline_revision=baseline_revision,
        candidate_revision=candidate_revision,
        baseline_fingerprint=baseline_fingerprint,
        candidate_fingerprint=candidate_fingerprint,
        baseline_runs=baseline,
        candidate_runs=candidate,
        minimum_pairs=minimum_pairs,
        minimum_win_rate_lower_bound=minimum_win_rate_lower_bound,
        minimum_mean_score_delta=minimum_mean_score_delta,
    )
    report["verification_status"] = "trusted_signed_benchmark_loader"
    report["signing_key_id"] = expected_signing_key_id
    report["automatic_promotion"] = False
    report["human_review_required"] = True
    return report



def evaluate_postgres_signed_skill_revisions(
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
    minimum_win_rate_lower_bound: float = 0.5,
    minimum_mean_score_delta: float = 0.02,
) -> dict[str, Any]:
    """Evaluate directly from the PostgreSQL store's signature-verifying read path."""
    loader = getattr(evidence_store, "list_benchmark_observations", None)
    if not callable(loader):
        raise TypeError("evidence_store must expose list_benchmark_observations")
    actual_key_id = getattr(evidence_store, "expected_key_id", None)
    if actual_key_id != expected_signing_key_id:
        raise PermissionError("evidence store is not configured with the expected signing key")

    return evaluate_signed_skill_revision(
        load_verified_observations=loader,
        expected_signing_key_id=expected_signing_key_id,
        benchmark_id=benchmark_id,
        benchmark_version=benchmark_version,
        baseline_revision=baseline_revision,
        candidate_revision=candidate_revision,
        baseline_fingerprint=baseline_fingerprint,
        candidate_fingerprint=candidate_fingerprint,
        minimum_pairs=minimum_pairs,
        minimum_win_rate_lower_bound=minimum_win_rate_lower_bound,
        minimum_mean_score_delta=minimum_mean_score_delta,
    )
