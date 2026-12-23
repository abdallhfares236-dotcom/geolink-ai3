from __future__ import annotations

import pytest

from skill_benchmark import BenchmarkPolicy, evaluate_paired_benchmark


def rows(revision, *, quality, passed=True, duration=100, cost=0.01, secure=True, count=5):
    return [
        {
            "benchmark_id": "coding-core",
            "benchmark_version": "1.0.0",
            "task_id": f"task-{index}",
            "skill_revision": revision,
            "passed": passed,
            "quality_score": quality,
            "duration_ms": duration,
            "cost_usd": cost,
            "security_passed": secure,
            "runner_id": "isolated-runner-a",
            "run_id": f"run-{revision}",
            "evidence_ref": f"artifact://{revision}/{index}",
        }
        for index in range(count)
    ]


def test_paired_benchmark_approves_only_review_after_measured_improvement():
    result = evaluate_paired_benchmark(
        rows("rev-a", quality=0.70, duration=100, cost=0.01),
        rows("rev-b", quality=0.82, duration=105, cost=0.011),
        baseline_revision="rev-a",
        candidate_revision="rev-b",
    )

    assert result["status"] == "eligible_for_human_review"
    assert result["eligible_for_human_review"] is True
    assert result["automatic_promotion"] is False
    assert result["skill_mutated"] is False
    assert result["worker_permissions_changed"] is False
    assert result["deltas"]["mean_quality"] == 0.12
    assert result["verification_status"] == "unverified_runner_output"
    assert len(result["evidence_digest"]) == 64


def test_paired_benchmark_blocks_small_sample_sets():
    result = evaluate_paired_benchmark(
        rows("rev-a", quality=0.7, count=4),
        rows("rev-b", quality=0.9, count=4),
        baseline_revision="rev-a",
        candidate_revision="rev-b",
    )
    assert result["status"] == "insufficient_evidence"
    assert result["eligible_for_human_review"] is False


def test_paired_benchmark_requires_identical_task_sets_and_revisions():
    baseline = rows("rev-a", quality=0.7)
    candidate = rows("rev-b", quality=0.9)
    candidate[-1]["task_id"] = "different-task"
    with pytest.raises(ValueError, match="same task IDs"):
        evaluate_paired_benchmark(
            baseline, candidate, baseline_revision="rev-a", candidate_revision="rev-b"
        )
    with pytest.raises(ValueError, match="does not match"):
        evaluate_paired_benchmark(
            baseline, rows("wrong-revision", quality=0.9),
            baseline_revision="rev-a", candidate_revision="rev-b"
        )


def test_paired_benchmark_security_regression_blocks_review():
    result = evaluate_paired_benchmark(
        rows("rev-a", quality=0.7),
        rows("rev-b", quality=0.95, secure=False),
        baseline_revision="rev-a",
        candidate_revision="rev-b",
    )
    assert result["eligible_for_human_review"] is False
    assert result["checks"]["security_gate_passed"] is False


def test_paired_benchmark_latency_and_cost_regressions_block_review():
    result = evaluate_paired_benchmark(
        rows("rev-a", quality=0.7, duration=100, cost=0.01),
        rows("rev-b", quality=0.95, duration=150, cost=0.02),
        baseline_revision="rev-a",
        candidate_revision="rev-b",
    )
    assert result["checks"]["latency_budget_met"] is False
    assert result["checks"]["cost_budget_met"] is False
    assert result["eligible_for_human_review"] is False


def test_paired_benchmark_blocks_quality_or_success_regression():
    result = evaluate_paired_benchmark(
        rows("rev-a", quality=0.8, passed=True),
        rows("rev-b", quality=0.79, passed=False),
        baseline_revision="rev-a",
        candidate_revision="rev-b",
    )
    assert result["checks"]["minimum_quality_gain_met"] is False
    assert result["checks"]["success_rate_non_regression"] is False


def test_paired_benchmark_rejects_duplicate_tasks_invalid_numbers_and_mixed_suites():
    duplicate = rows("rev-a", quality=0.7)
    duplicate[-1]["task_id"] = duplicate[0]["task_id"]
    with pytest.raises(ValueError, match="duplicate task_id"):
        evaluate_paired_benchmark(
            duplicate, rows("rev-b", quality=0.9),
            baseline_revision="rev-a", candidate_revision="rev-b"
        )
    invalid = rows("rev-b", quality=0.9)
    invalid[0]["quality_score"] = float("nan")
    with pytest.raises(ValueError, match="quality_score"):
        evaluate_paired_benchmark(
            rows("rev-a", quality=0.7), invalid,
            baseline_revision="rev-a", candidate_revision="rev-b"
        )
    mixed = rows("rev-b", quality=0.9)
    mixed[0]["benchmark_version"] = "2.0"
    with pytest.raises(ValueError, match="one benchmark suite"):
        evaluate_paired_benchmark(
            rows("rev-a", quality=0.7), mixed,
            baseline_revision="rev-a", candidate_revision="rev-b"
        )


def test_benchmark_policy_rejects_unsafe_thresholds():
    with pytest.raises(ValueError):
        BenchmarkPolicy(minimum_samples=0)
    with pytest.raises(ValueError):
        BenchmarkPolicy(maximum_latency_regression_ratio=0.5)



def test_paired_benchmark_rejects_different_suite_versions_between_revisions():
    baseline = rows("rev-a", quality=0.7)
    candidate = rows("rev-b", quality=0.9)
    for record in candidate:
        record["benchmark_id"] = "other-suite"
    with pytest.raises(ValueError, match="same benchmark suite"):
        evaluate_paired_benchmark(
            baseline, candidate, baseline_revision="rev-a", candidate_revision="rev-b"
        )



def test_benchmark_normalization_ignores_unrecognized_runner_metadata():
    baseline = rows("rev-a", quality=0.7)
    candidate = rows("rev-b", quality=0.9)
    baseline[0]["untrusted_extra"] = object()
    candidate[0]["untrusted_extra"] = object()
    result = evaluate_paired_benchmark(
        baseline, candidate, baseline_revision="rev-a", candidate_revision="rev-b"
    )
    assert result["eligible_for_human_review"] is True


def test_benchmark_identity_fields_must_be_strings():
    baseline = rows("rev-a", quality=0.7)
    candidate = rows("rev-b", quality=0.9)
    candidate[0]["task_id"] = 123
    with pytest.raises(ValueError, match="task_id must be a string"):
        evaluate_paired_benchmark(
            baseline, candidate, baseline_revision="rev-a", candidate_revision="rev-b"
        )
