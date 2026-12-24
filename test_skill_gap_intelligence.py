from __future__ import annotations

import pytest

from skill_gap_intelligence import detect_skill_gaps


def report(agent_id, samples, successes):
    failures = samples - successes
    return {
        "agent_id": agent_id,
        "observed_execution_samples": samples,
        "observed_execution_successes": successes,
        "observed_execution_failures": failures,
        "observed_execution_success_rate": successes / samples if samples else None,
        "observed_execution_unverified_samples": samples,
        "verified_samples": 0,
    }


def test_skill_gap_detection_recommends_benchmark_for_sustained_low_observed_success():
    result = detect_skill_gaps([
        report("coding_worker", 8, 3),
        report("testing_worker", 8, 7),
    ])

    assert result["recommendation_count"] == 1
    proposal = result["recommendations"][0]
    assert proposal["worker_id"] == "coding_worker"
    assert proposal["skill_id"] == "coding"
    assert proposal["observed_success_rate"] == 0.375
    assert proposal["severity"] == "high"
    assert proposal["signal_class"] == "unverified_operational_telemetry"
    assert proposal["recommended_action"] == "design_and_run_controlled_skill_benchmark"
    assert proposal["requires_independent_benchmark"] is True
    assert proposal["requires_human_review"] is True
    assert proposal["skill_modified"] is False
    assert result["automatic_training_performed"] is False
    assert result["automatic_skill_promotion_performed"] is False
    assert result["worker_activation_performed"] is False


def test_skill_gap_detection_ignores_small_samples_and_unknown_workers():
    result = detect_skill_gaps([
        report("coding_worker", 4, 0),
        report("unknown_worker", 8, 0),
        report("testing_worker", 8, 8),
    ])

    assert result["recommendation_count"] == 0
    assert result["insufficient_data_agents"] == ["coding_worker"]
    assert result["unmapped_workers"] == ["unknown_worker"]


def test_skill_gap_detection_uses_configurable_thresholds_and_stable_order():
    result = detect_skill_gaps(
        [report("testing_worker", 10, 7), report("coding_worker", 10, 6)],
        minimum_samples=10,
        success_threshold=0.75,
    )

    assert [item["worker_id"] for item in result["recommendations"]] == [
        "coding_worker", "testing_worker",
    ]
    assert all(item["severity"] == "medium" for item in result["recommendations"])


def test_skill_gap_detection_rejects_inconsistent_or_duplicate_reports():
    with pytest.raises(ValueError, match="inconsistent"):
        detect_skill_gaps([{
            **report("coding_worker", 8, 4),
            "observed_execution_success_rate": 0.9,
        }])
    with pytest.raises(ValueError, match="duplicate"):
        detect_skill_gaps([
            report("coding_worker", 8, 4),
            report("coding_worker", 8, 4),
        ])


@pytest.mark.parametrize("threshold", [-0.1, 1.1, float("nan"), True])
def test_skill_gap_detection_rejects_invalid_thresholds(threshold):
    with pytest.raises(ValueError):
        detect_skill_gaps([], success_threshold=threshold)


def test_skill_gap_detection_rejects_invalid_sample_count():
    with pytest.raises(ValueError, match="sample counts"):
        detect_skill_gaps([{
            **report("coding_worker", 8, 4),
            "observed_execution_failures": 5,
        }])


def test_skill_gap_proposal_flows_into_paired_evaluation_without_activation():
    from skill_gap_intelligence import evaluate_skill_gap_candidate

    proposal = detect_skill_gaps([report("coding_worker", 8, 3)])["recommendations"][0]
    baseline = [
        {"case_id": f"case-{i}", "score": 0.5, "passed": True,
         "verified": True, "source": "integration_test", "evidence_ref": f"base://{i}"}
        for i in range(8)
    ]
    candidate = [
        {"case_id": f"case-{i}", "score": 0.8, "passed": True,
         "verified": True, "source": "integration_test", "evidence_ref": f"candidate://{i}"}
        for i in range(8)
    ]
    result = evaluate_skill_gap_candidate(
        proposal,
        benchmark_id="coding-v1",
        baseline_revision="r1",
        candidate_revision="r2",
        baseline_fingerprint="a" * 64,
        candidate_fingerprint="b" * 64,
        baseline_runs=baseline,
        candidate_runs=candidate,
    )
    assert result["worker_id"] == "coding_worker"
    assert result["skill_id"] == "coding"
    assert result["evaluation"]["status"] == "candidate_improved"
    assert result["proposal_remains_non_activating"] is True
    assert result["human_review_required"] is True


def test_skill_gap_proposal_rejects_activation_or_missing_benchmark_gate():
    from skill_gap_intelligence import evaluate_skill_gap_candidate

    with pytest.raises(ValueError, match="independent benchmark"):
        evaluate_skill_gap_candidate(
            {"worker_id": "coding_worker", "skill_id": "coding"},
            benchmark_id="suite", baseline_revision="r1", candidate_revision="r2",
            baseline_fingerprint="a" * 64, candidate_fingerprint="b" * 64,
            baseline_runs=[], candidate_runs=[],
        )


def test_signed_skill_gap_candidate_uses_verified_postgres_evidence_bridge():
    from skill_gap_intelligence import evaluate_signed_skill_gap_candidate

    proposal = {
        "worker_id": "coding_worker",
        "skill_id": "coding",
        "signal_class": "unverified_operational_telemetry",
        "requires_independent_benchmark": True,
        "skill_modified": False,
        "worker_permissions_changed": False,
    }

    class SignedEvidenceStore:
        expected_key_id = "geolink-test-key-v1"

        def list_benchmark_observations(self, *, benchmark_id, benchmark_version, skill_revision):
            score = 0.5 if skill_revision == "r1" else 0.8
            return [
                {
                    "signature_verified": True,
                    "signing_key_id": self.expected_key_id,
                    "benchmark_id": benchmark_id,
                    "benchmark_version": benchmark_version,
                    "skill_revision": skill_revision,
                    "skill_content_sha256": "a" * 64 if skill_revision == "r1" else "b" * 64,
                    "task_id": f"case-{index}",
                    "quality_score": score,
                    "passed": True,
                    "evidence_ref": f"signed://{skill_revision}/{index}",
                }
                for index in range(8)
            ]

    result = evaluate_signed_skill_gap_candidate(
        proposal,
        evidence_store=SignedEvidenceStore(),
        expected_signing_key_id="geolink-test-key-v1",
        benchmark_id="coding-v1",
        benchmark_version="1",
        baseline_revision="r1",
        candidate_revision="r2",
        baseline_fingerprint="a" * 64,
        candidate_fingerprint="b" * 64,
    )
    assert result["evaluation"]["status"] == "candidate_improved"
    assert result["evaluation"]["verification_status"] == "trusted_signed_benchmark_loader"
    assert result["evidence_source"] == "postgresql_signed_benchmark"
    assert result["proposal_remains_non_activating"] is True
    assert result["human_review_required"] is True
    assert result["automatic_skill_promotion_performed"] is False


def test_signed_skill_gap_candidate_rejects_untrusted_key_before_evaluation():
    from skill_gap_intelligence import evaluate_signed_skill_gap_candidate

    proposal = {
        "worker_id": "coding_worker", "skill_id": "coding",
        "requires_independent_benchmark": True, "skill_modified": False,
        "worker_permissions_changed": False,
    }

    class WrongKeyStore:
        expected_key_id = "unexpected-key"

        def list_benchmark_observations(self, **kwargs):
            return []

    with pytest.raises(PermissionError, match="expected signing key"):
        evaluate_signed_skill_gap_candidate(
            proposal, evidence_store=WrongKeyStore(),
            expected_signing_key_id="trusted-key", benchmark_id="coding-v1",
            benchmark_version="1", baseline_revision="r1", candidate_revision="r2",
            baseline_fingerprint="a" * 64, candidate_fingerprint="b" * 64,
        )


def test_signed_skill_gap_evaluation_is_persisted_without_activation():
    from skill_gap_intelligence import evaluate_and_record_signed_skill_gap_candidate

    proposal = {
        "worker_id": "coding_worker", "skill_id": "coding",
        "signal_class": "unverified_operational_telemetry",
        "requires_independent_benchmark": True, "skill_modified": False,
        "worker_permissions_changed": False,
    }

    class SignedEvidenceStore:
        expected_key_id = "approved-key"

        def list_benchmark_observations(self, *, benchmark_id, benchmark_version, skill_revision):
            score = 0.4 if skill_revision == "baseline" else 0.9
            return [
                {
                    "signature_verified": True, "signing_key_id": self.expected_key_id,
                    "benchmark_id": benchmark_id, "benchmark_version": benchmark_version,
                    "skill_revision": skill_revision,
                    "skill_content_sha256": "a" * 64 if skill_revision == "baseline" else "b" * 64,
                    "task_id": f"case-{i}",
                    "quality_score": score, "passed": True,
                    "evidence_ref": f"signed://{skill_revision}/{i}",
                }
                for i in range(8)
            ]

    class AppendOnlyEvaluationStore:
        def __init__(self):
            self.records = []

        def record(self, *, evaluation_id, evaluation):
            receipt = {"evaluation_id": evaluation_id, "evaluation_sha256": "f" * 64, "created": True}
            self.records.append((evaluation_id, evaluation))
            return receipt

    store = AppendOnlyEvaluationStore()
    result = evaluate_and_record_signed_skill_gap_candidate(
        proposal, evaluation_id="eval-coding-001",
        evidence_store=SignedEvidenceStore(), evaluation_store=store,
        expected_signing_key_id="approved-key", benchmark_id="coding-v1",
        benchmark_version="1", baseline_revision="baseline", candidate_revision="candidate",
        baseline_fingerprint="a" * 64, candidate_fingerprint="b" * 64,
    )
    assert result["evaluation"]["status"] == "candidate_improved"
    assert result["durably_recorded"] is True
    assert result["persistence"]["created"] is True
    assert store.records[0][0] == "eval-coding-001"
    assert store.records[0][1]["automatic_promotion"] is False
    assert result["activation_performed"] is False


def test_signed_skill_gap_persistence_rejects_missing_append_only_store():
    from skill_gap_intelligence import evaluate_and_record_signed_skill_gap_candidate

    with pytest.raises(TypeError, match="append-only record method"):
        evaluate_and_record_signed_skill_gap_candidate(
            {}, evaluation_id="eval-1", evidence_store=object(), evaluation_store=object(),
            expected_signing_key_id="key", benchmark_id="suite", benchmark_version="1",
            baseline_revision="r1", candidate_revision="r2",
            baseline_fingerprint="a" * 64, candidate_fingerprint="b" * 64,
        )


def test_signed_skill_gap_pipeline_persists_and_opens_human_review():
    from skill_gap_intelligence import evaluate_persist_and_request_skill_review
    from postgres_skill_effectiveness_store import PostgreSQLSkillEffectivenessStore

    proposal = {
        "worker_id": "coding_worker", "skill_id": "coding",
        "requires_independent_benchmark": True, "skill_modified": False,
        "worker_permissions_changed": False,
    }

    class SignedEvidenceStore:
        expected_key_id = "pipeline-key"

        def list_benchmark_observations(self, *, benchmark_id, benchmark_version, skill_revision):
            score = 0.35 if skill_revision == "old" else 0.88
            return [
                {
                    "signature_verified": True, "signing_key_id": self.expected_key_id,
                    "benchmark_id": benchmark_id, "benchmark_version": benchmark_version,
                    "skill_revision": skill_revision,
                    "skill_content_sha256": "a" * 64 if skill_revision == "old" else "b" * 64,
                    "task_id": f"case-{i}",
                    "quality_score": score, "passed": True,
                    "evidence_ref": f"signed://{skill_revision}/{i}",
                }
                for i in range(8)
            ]

    class MemoryEvaluationStore:
        def __init__(self):
            self.rows = {}

        def record(self, *, evaluation_id, evaluation):
            import hashlib, json
            payload = json.dumps(evaluation, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
            digest = hashlib.sha256(payload.encode()).hexdigest()
            existing = self.rows.get(evaluation_id)
            if existing and existing["evaluation_sha256"] != digest:
                raise ValueError("conflicting replay")
            self.rows[evaluation_id] = {
                "evaluation_id": evaluation_id, "evaluation": evaluation,
                "evaluation_sha256": digest,
            }
            return {"evaluation_id": evaluation_id, "evaluation_sha256": digest, "created": existing is None}

        def get(self, evaluation_id):
            return self.rows.get(evaluation_id)

    class ApprovalStore:
        def __init__(self):
            self.rows = {}
        def create_request(self, **kwargs):
            request_id = "review-pipeline-1"
            self.rows[request_id] = {
                **kwargs, "request_id": request_id,
                "arguments_digest": "a" * 64, "definition_digest": "b" * 64,
                "status": "pending",
            }
            return {"request_id": request_id, "status": "pending"}
        def list_requests(self, *, status, limit):
            return [x for x in self.rows.values() if x["status"] == status][:limit]
        def get_request(self, request_id):
            return self.rows.get(request_id)

    class ApprovalService:
        def __init__(self):
            self.store = ApprovalStore()
        def request(self, **kwargs):
            return self.store.create_request(**kwargs)

    evaluation_store, approvals = MemoryEvaluationStore(), ApprovalService()
    result = evaluate_persist_and_request_skill_review(
        proposal, evaluation_id="pipeline-eval-1",
        evidence_store=SignedEvidenceStore(), evaluation_store=evaluation_store,
        approval_service=approvals, expected_signing_key_id="pipeline-key",
        benchmark_id="coding-v2", benchmark_version="2",
        baseline_revision="old", candidate_revision="new",
        baseline_fingerprint="a" * 64, candidate_fingerprint="b" * 64,
    )
    assert result["evaluation"]["status"] == "candidate_improved"
    assert result["durably_recorded"] is True
    assert result["human_review"]["status"] == "pending"
    assert result["review_request_created"] is True
    assert result["activation_performed"] is False
    assert result["worker_dispatch_performed"] is False
    assert result["provider_approval_changed"] is False
    assert approvals.store.rows["review-pipeline-1"]["tool_name"] == "skill.effectiveness.review"
