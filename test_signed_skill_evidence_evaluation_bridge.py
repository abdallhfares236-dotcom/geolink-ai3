from __future__ import annotations

import pytest

from signed_skill_evidence_evaluation_bridge import evaluate_signed_skill_revision


KEY = "benchmark-key-01"
BASE = "1" * 64
CANDIDATE = "2" * 64


def rows(revision: str, score: float, passed: bool = True):
    return [{
        "task_id": f"case-{i}",
        "quality_score": score,
        "passed": passed,
        "benchmark_id": "core",
        "benchmark_version": "1.0",
        "skill_revision": revision,
        "skill_content_sha256": BASE if revision == "baseline" else CANDIDATE,
        "evidence_ref": f"sha256:{revision[:8]}-{i}",
        "signature_verified": True,
        "signing_key_id": KEY,
    } for i in range(8)]


def run(loader):
    return evaluate_signed_skill_revision(
        load_verified_observations=loader,
        expected_signing_key_id=KEY,
        benchmark_id="core",
        benchmark_version="1.0",
        baseline_revision="baseline",
        candidate_revision="candidate",
        baseline_fingerprint=BASE,
        candidate_fingerprint=CANDIDATE,
        minimum_pairs=8,
    )


def test_signed_evidence_bridge_accepts_verified_paired_observations():
    def loader(**kwargs):
        return rows(kwargs["skill_revision"], 0.5 if kwargs["skill_revision"] == "baseline" else 0.8)
    report = run(loader)
    assert report["status"] == "candidate_improved"
    assert report["verification_status"] == "trusted_signed_benchmark_loader"
    assert report["signing_key_id"] == KEY
    assert report["automatic_promotion"] is False
    assert report["human_review_required"] is True


def test_signed_evidence_bridge_rejects_unverified_observation():
    def loader(**kwargs):
        data = rows(kwargs["skill_revision"], 0.8)
        data[0]["signature_verified"] = False
        return data
    with pytest.raises(PermissionError, match="signature provenance"):
        run(loader)


def test_signed_evidence_bridge_rejects_content_fingerprint_mismatch():
    def wrong_content(**kwargs):
        data = rows(kwargs["skill_revision"], 0.8)
        data[0]["skill_content_sha256"] = "f" * 64
        return data
    with pytest.raises(PermissionError, match="content fingerprint"):
        run(wrong_content)


def test_signed_evidence_bridge_rejects_wrong_signing_key():
    def loader(**kwargs):
        data = rows(kwargs["skill_revision"], 0.8)
        data[0]["signing_key_id"] = "attacker-key"
        return data
    with pytest.raises(PermissionError, match="untrusted signing key"):
        run(loader)


def test_signed_evidence_bridge_rejects_wrong_suite_revision_and_empty_data():
    def wrong_suite(**kwargs):
        data = rows(kwargs["skill_revision"], 0.8)
        data[0]["benchmark_version"] = "9.9"
        return data
    with pytest.raises(ValueError, match="version"):
        run(wrong_suite)

    with pytest.raises(ValueError, match="non-empty"):
        run(lambda **kwargs: [])


def test_signed_evidence_bridge_rejects_non_callable_loader():
    with pytest.raises(TypeError, match="callable"):
        evaluate_signed_skill_revision(
            load_verified_observations=None,
            expected_signing_key_id=KEY,
            benchmark_id="core",
            benchmark_version="1.0",
            baseline_revision="baseline",
            candidate_revision="candidate",
            baseline_fingerprint=BASE,
            candidate_fingerprint=CANDIDATE,
        )
