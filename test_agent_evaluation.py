from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text

from agent_evaluation import AgentEvaluationLedger, wilson_lower_bound
from postgres_agent_evaluation_ledger import PostgreSQLEvaluationLedger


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



def test_postgres_ledger_persists_idempotent_evidence_and_uses_same_promotion_policy(monkeypatch):
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    monkeypatch.setattr(engine.dialect, "name", "postgresql")
    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TABLE geolink_agent_evaluation_evidence (
                record_id VARCHAR(160) PRIMARY KEY,
                agent_id VARCHAR(120) NOT NULL,
                source VARCHAR(40) NOT NULL,
                passed BOOLEAN NOT NULL,
                verified BOOLEAN NOT NULL,
                evidence_ref TEXT NOT NULL,
                observed_at TEXT NOT NULL
            )
        """))
    ledger = PostgreSQLEvaluationLedger(
        engine, evidence_verifier=lambda evidence: evidence["evidence_ref"].startswith(("run://", "ci://"))
    )
    try:
        for index in range(8):
            result = ledger.record(
                agent_id="durable-worker", source="production_task",
                passed=True, verified=True,
                evidence_ref=f"run://task/{index}", record_id=f"durable-task-{index}",
                observed_at=f"2027-01-01T12:00:{index:02d}+00:00",
            )
            assert result["stored"] is True
            assert result["replayed"] is False
        replay = ledger.record(
            agent_id="durable-worker", source="production_task",
            passed=True, verified=True, evidence_ref="run://task/0",
            record_id="durable-task-0",
            observed_at="2027-01-01T12:00:00+00:00",
        )
        assert replay["replayed"] is True
        assert ledger.promotion_decision("durable-worker")["eligible_for_review"] is False
        ledger.record(
            agent_id="durable-worker", source="integration_test",
            passed=True, verified=True, evidence_ref="ci://integration/1",
            record_id="durable-integration-1",
            observed_at="2027-01-01T12:01:00+00:00",
        )
        decision = ledger.promotion_decision("durable-worker")
        assert decision["eligible_for_review"] is True
        assert decision["automatic_approval"] is False
        assert decision["report"]["verified_samples"] == 9
    finally:
        engine.dispose()



def test_postgres_ledger_rejects_non_boolean_outcomes_and_oversized_ids(monkeypatch):
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    monkeypatch.setattr(engine.dialect, "name", "postgresql")
    ledger = PostgreSQLEvaluationLedger(engine)
    try:
        with pytest.raises(ValueError, match="must be booleans"):
            ledger.record(
                agent_id="worker", source="production_task",
                passed="yes", verified=True, evidence_ref="run://1",
            )
        with pytest.raises(ValueError, match="agent_id"):
            ledger.record(
                agent_id="w" * 121, source="production_task",
                passed=True, verified=True, evidence_ref="run://1",
            )
        with pytest.raises(ValueError, match="record_id"):
            ledger.record(
                agent_id="worker", source="production_task",
                passed=True, verified=True, evidence_ref="run://1",
                record_id="r" * 161,
            )
    finally:
        engine.dispose()



def test_postgres_ledger_requires_independent_verifier_for_verified_records(monkeypatch):
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    monkeypatch.setattr(engine.dialect, "name", "postgresql")
    try:
        ledger = PostgreSQLEvaluationLedger(engine)
        with pytest.raises(ValueError, match="independent evidence_verifier"):
            ledger.record(
                agent_id="worker", source="production_task",
                passed=True, verified=True, evidence_ref="run://task/1",
            )
        rejected = PostgreSQLEvaluationLedger(
            engine, evidence_verifier=lambda evidence: False
        )
        with pytest.raises(ValueError, match="not independently verified"):
            rejected.record(
                agent_id="worker", source="production_task",
                passed=True, verified=True, evidence_ref="run://task/1",
            )
    finally:
        engine.dispose()
