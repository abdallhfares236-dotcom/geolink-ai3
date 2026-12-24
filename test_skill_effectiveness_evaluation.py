from __future__ import annotations
import pytest
from skill_effectiveness_evaluation import evaluate_skill_revision

BASE = "a" * 64
CANDIDATE = "b" * 64


def observation(case_id, score, *, passed=True, source="integration_test", verified=True, prefix="run"):
    return {
        "case_id": case_id, "score": score, "passed": passed, "verified": verified,
        "source": source, "evidence_ref": f"ci://{prefix}/{case_id}",
    }


def compare(before, after, **kwargs):
    return evaluate_skill_revision(
        benchmark_id="coding-suite-v1",
        baseline_revision="skill-r4", candidate_revision="skill-r5",
        baseline_fingerprint=BASE, candidate_fingerprint=CANDIDATE,
        baseline_runs=before, candidate_runs=after, **kwargs,
    )


def test_candidate_revision_requires_repeated_paired_verified_improvement():
    before = [observation(f"case-{i}", 0.60, prefix="baseline") for i in range(8)]
    after = [observation(f"case-{i}", 0.90, prefix="candidate") for i in range(8)]
    result = compare(before, after)

    assert result["status"] == "candidate_improved"
    assert result["paired_cases"] == 8
    assert result["baseline_fingerprint"] == BASE
    assert result["candidate_fingerprint"] == CANDIDATE
    assert result["candidate_wins"] == 8
    assert result["baseline_wins"] == 0
    assert result["mean_score_delta"] == 0.3
    assert result["candidate_win_rate_wilson_lower_bound_95"] > 0.5
    assert result["automatic_promotion"] is False
    assert result["skill_modified"] is False
    assert result["worker_permissions_changed"] is False
    assert result["benchmark_execution_performed"] is False
    assert result["human_review_required"] is True


def test_insufficient_pairs_never_claim_improvement_even_when_all_pairs_win():
    before = [observation(f"case-{i}", 0.2) for i in range(3)]
    after = [observation(f"case-{i}", 0.9) for i in range(3)]
    result = compare(before, after)
    assert result["status"] == "insufficient_evidence"
    assert result["candidate_wins"] == 3


def test_mixed_and_tied_results_do_not_pass_conservative_gate():
    before = [observation(f"case-{i}", 0.5) for i in range(8)]
    scores = [0.9, 0.9, 0.9, 0.9, 0.1, 0.1, 0.5, 0.5]
    after = [observation(f"case-{i}", scores[i]) for i in range(8)]
    result = compare(before, after)
    assert result["status"] == "no_measured_improvement"
    assert result["candidate_wins"] == 4
    assert result["baseline_wins"] == 2
    assert result["ties"] == 2


def test_identical_case_ids_are_required_for_a_paired_comparison():
    with pytest.raises(ValueError, match="identical"):
        compare([observation("a", 0.5)], [observation("b", 0.8)])


def test_unverified_and_mock_observations_are_rejected():
    with pytest.raises(ValueError, match="unverified"):
        compare([observation("a", 0.5, verified=False)], [observation("a", 0.8)])
    with pytest.raises(ValueError, match="mock"):
        compare([observation("a", 0.5, source="mock_simulation")], [observation("a", 0.8)])


def test_duplicate_cases_and_invalid_scores_are_rejected():
    with pytest.raises(ValueError, match="duplicate"):
        compare([observation("a", 0.5), observation("a", 0.4)],
                [observation("a", 0.8)])
    with pytest.raises(ValueError, match="between 0 and 1"):
        compare([observation("a", 1.5)], [observation("a", 0.8)])


@pytest.mark.parametrize("kwargs", [
    {"minimum_pairs": 0},
    {"minimum_win_rate_lower_bound": float("nan")},
    {"minimum_mean_score_delta": True},
])
def test_invalid_evaluation_thresholds_are_rejected(kwargs):
    with pytest.raises(ValueError):
        compare([observation("a", 0.5)], [observation("a", 0.8)], **kwargs)


def test_same_revision_or_fingerprint_is_rejected():
    before = [observation("a", 0.5)]
    after = [observation("a", 0.8)]
    with pytest.raises(ValueError, match="revisions must differ"):
        evaluate_skill_revision(
            benchmark_id="suite", baseline_revision="r1", candidate_revision="r1",
            baseline_fingerprint=BASE, candidate_fingerprint=CANDIDATE,
            baseline_runs=before, candidate_runs=after,
        )
    with pytest.raises(ValueError, match="fingerprint must differ"):
        evaluate_skill_revision(
            benchmark_id="suite", baseline_revision="r1", candidate_revision="r2",
            baseline_fingerprint=BASE, candidate_fingerprint=BASE,
            baseline_runs=before, candidate_runs=after,
        )


def test_score_gain_cannot_hide_a_candidate_pass_regression():
    before = [
        observation(f"case-{i}", 0.60, passed=True, prefix="baseline")
        for i in range(8)
    ]
    after = [
        observation(f"case-{i}", 0.95, passed=(i != 0), prefix="candidate")
        for i in range(8)
    ]
    result = compare(before, after)
    assert result["mean_score_delta"] > 0.02
    assert result["pass_regressions"] == 1
    assert result["status"] == "no_measured_improvement"
