from __future__ import annotations

import pytest

from agent_evaluation import AgentEvaluationLedger, wilson_lower_bound


def test_wilson_bound_is_conservative_and_validates_inputs():
    assert wilson_lower_bound(8, 8) > 0.65
    assert wilson_lower_bound(4, 8) < 0.5
    assert wilson_lower_bound(0, 0) == 0.0
    with pytest.raises(ValueError):
        wilson_lower_bound(1, 1, z=0)


def test_mock_and_unverified_records_never_improve_readiness():
    ledger = AgentEvaluationLedger()
    ledger.record(
        agent_id="worker-a", source="mock_simulation", passed=True,
        verified=True, evidence_ref="ci://mock-drill/1", record_id="mock-1",
    )
    ledger.record(
        agent_id="worker-a", source="production_task", passed=True,
        verified=False, evidence_ref="",
        record_id="unverified-1",
    )
    report = ledger.report("worker-a")
    assert report["verified_samples"] == 0
    assert report["mock_records_excluded"] == 1
    assert report["unverified_records_excluded"] == 1
    assert ledger.promotion_decision("worker-a")["eligible_for_review"] is False


def test_promotion_requires_repeated_verified_success_and_test_evidence():
    ledger = AgentEvaluationLedger(minimum_verified_samples=8, minimum_lower_bound=0.65)
    for index in range(8):
        ledger.record(
            agent_id="worker-b", source="production_task", passed=True,
            verified=True, evidence_ref=f"run://task/{index}", record_id=f"task-{index}",
        )
    blocked = ledger.promotion_decision("worker-b")
    assert blocked["eligible_for_review"] is False
    assert "verified unit or integration test" in " ".join(blocked["reasons"])

    ledger.record(
        agent_id="worker-b", source="integration_test", passed=True,
        verified=True, evidence_ref="ci://run/123", record_id="integration-1",
    )
    eligible = ledger.promotion_decision("worker-b")
    assert eligible["eligible_for_review"] is True
    assert eligible["automatic_approval"] is False
    assert eligible["report"]["verified_samples"] == 9


def test_failed_verified_test_blocks_promotion():
    ledger = AgentEvaluationLedger()
    for index in range(8):
        ledger.record(
            agent_id="worker-c", source="production_task", passed=True,
            verified=True, evidence_ref=f"task://{index}", record_id=f"task-{index}",
        )
    ledger.record(
        agent_id="worker-c", source="unit_test", passed=False,
        verified=True, evidence_ref="ci://failed/1", record_id="failed-test",
    )
    decision = ledger.promotion_decision("worker-c")
    assert decision["eligible_for_review"] is False
    assert "failed verified tests must be resolved" in decision["reasons"]


def test_evidence_ids_are_idempotent_but_cannot_be_rewritten():
    ledger = AgentEvaluationLedger()
    args = dict(
        agent_id="worker-d", source="production_task", passed=True,
        verified=True, evidence_ref="run://one", record_id="stable-id",
        observed_at="2026-12-21T00:00:00+00:00",
    )
    first = ledger.record(**args)
    assert ledger.record(**args) == first
    with pytest.raises(ValueError):
        ledger.record(**{**args, "passed": False})
    with pytest.raises(ValueError):
        ledger.record(
            agent_id="worker-d", source="production_task", passed=True,
            verified=True, evidence_ref="",
        )



def test_report_separates_unverified_execution_telemetry_from_promotion_evidence():
    ledger = AgentEvaluationLedger()
    ledger.record(
        agent_id="worker-telemetry", source="mock_simulation", passed=True,
        verified=False, evidence_ref="queue://jobs/mock-1", record_id="mock-outcome-1",
    )
    ledger.record(
        agent_id="worker-telemetry", source="production_task", passed=False,
        verified=False, evidence_ref="queue://jobs/real-2", record_id="real-outcome-2",
    )

    report = ledger.report("worker-telemetry")
    assert report["observed_execution_samples"] == 2
    assert report["observed_execution_successes"] == 1
    assert report["observed_execution_failures"] == 1
    assert report["observed_execution_success_rate"] == 0.5
    assert report["observed_execution_unverified_samples"] == 2
    assert report["verified_samples"] == 0
    assert ledger.promotion_decision("worker-telemetry")["eligible_for_review"] is False
