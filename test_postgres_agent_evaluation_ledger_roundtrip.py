from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from postgres_agent_evaluation import PostgreSQLAgentEvaluationLedger


DATABASE_URL = os.getenv("GEOLINK_TEST_POSTGRES_URL", "").strip()
pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="GEOLINK_TEST_POSTGRES_URL is not configured",
)


@pytest.fixture
def ledgers():
    parsed = make_url(DATABASE_URL)
    schema = "geolink_agent_eval_" + uuid.uuid4().hex[:12]
    admin = create_engine(parsed, future=True)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query).render_as_string(hide_password=False)
    engine_a = create_engine(scoped_url, pool_pre_ping=True, future=True)
    engine_b = create_engine(scoped_url, pool_pre_ping=True, future=True)
    verifier = lambda evidence: (
        isinstance(evidence.get("evidence_ref"), str)
        and evidence["evidence_ref"].startswith(("run://", "ci://"))
    )
    ledger_a = PostgreSQLAgentEvaluationLedger(
        scoped_url, engine=engine_a, evidence_verifier=verifier
    )
    ledger_b = PostgreSQLAgentEvaluationLedger(
        scoped_url, engine=engine_b, evidence_verifier=verifier
    )
    try:
        yield ledger_a, ledger_b, engine_a
    finally:
        engine_a.dispose()
        engine_b.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def test_evidence_is_durable_idempotent_and_shared_across_instances(ledgers):
    first, second, _ = ledgers
    evidence = dict(
        agent_id="research-worker",
        source="production_task",
        passed=True,
        verified=True,
        evidence_ref="run://production/goal-42/task-7",
        record_id="evidence-42-7",
        observed_at="2026-12-23T10:00:00+00:00",
    )
    inserted = first.record(**evidence)
    replayed = second.record(**evidence)
    assert inserted.record_id == replayed.record_id
    assert second.records_for("research-worker")[0].evidence_ref == evidence["evidence_ref"]

    with pytest.raises(ValueError, match="different evidence"):
        second.record(**{**evidence, "passed": False})


def test_mock_and_unverified_evidence_do_not_inflate_promotion(ledgers):
    first, second, _ = ledgers
    for index in range(8):
        first.record(
            agent_id="coder-worker", source="production_task", passed=True,
            verified=True, evidence_ref=f"run://task/{index}", record_id=f"prod-{index}",
        )
    first.record(
        agent_id="coder-worker", source="mock_simulation", passed=True,
        verified=True, evidence_ref="ci://mock/1", record_id="mock-1",
    )
    first.record(
        agent_id="coder-worker", source="production_task", passed=True,
        verified=False, evidence_ref="", record_id="unverified-1",
    )
    first.record(
        agent_id="coder-worker", source="integration_test", passed=True,
        verified=True, evidence_ref="ci://integration/1", record_id="test-1",
    )

    decision = second.promotion_decision("coder-worker")
    assert decision["eligible_for_review"] is True
    assert decision["automatic_approval"] is False
    assert decision["report"]["verified_samples"] == 9
    assert decision["report"]["mock_records_excluded"] == 1
    assert decision["report"]["unverified_records_excluded"] == 1


def test_failed_verified_test_blocks_promotion(ledgers):
    first, _, _ = ledgers
    for index in range(8):
        first.record(
            agent_id="security-worker", source="production_task", passed=True,
            verified=True, evidence_ref=f"run://secure-task/{index}",
            record_id=f"secure-prod-{index}",
        )
    first.record(
        agent_id="security-worker", source="unit_test", passed=False,
        verified=True, evidence_ref="ci://security-failure/1", record_id="failed-test",
    )
    decision = first.promotion_decision("security-worker")
    assert decision["eligible_for_review"] is False
    assert "failed verified tests must be resolved" in decision["reasons"]


def test_database_triggers_reject_evidence_mutation(ledgers):
    _, _, engine = ledgers
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO geolink_agent_evaluation_evidence
                (record_id,agent_id,source,passed,verified,evidence_ref,observed_at)
            VALUES
                ('immutable-1','worker','production_task',TRUE,TRUE,
                 'run://immutable/1','2026-12-23T10:00:00+00:00')
        """))
    with pytest.raises(Exception, match="append-only"):
        with engine.begin() as connection:
            connection.execute(text("""
                UPDATE geolink_agent_evaluation_evidence
                SET passed=FALSE WHERE record_id='immutable-1'
            """))
    with pytest.raises(Exception, match="append-only"):
        with engine.begin() as connection:
            connection.execute(text("""
                DELETE FROM geolink_agent_evaluation_evidence
                WHERE record_id='immutable-1'
            """))
