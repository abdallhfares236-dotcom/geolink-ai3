from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from postgres_agent_evaluation import PostgreSQLAgentEvaluationLedger


@pytest.fixture
def pg_ledger():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_eval_" + uuid.uuid4().hex[:12]
    admin = create_engine(url, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    parsed = make_url(url)
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query).render_as_string(hide_password=False)
    ledger = PostgreSQLAgentEvaluationLedger(
        scoped_url,
        evidence_verifier=lambda evidence: evidence["evidence_ref"].startswith(
            ("task://", "ci://", "mock://")
        ),
    )
    try:
        yield ledger, scoped_url
    finally:
        ledger.close()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_postgres_ledger_persists_and_is_idempotent(pg_ledger):
    ledger, url = pg_ledger
    args = dict(
        agent_id="coder",
        source="production_task",
        passed=True,
        verified=True,
        evidence_ref="task://verified/1",
        record_id="stable-record",
        observed_at="2026-12-21T00:00:00+00:00",
    )
    first = ledger.record(**args)
    replay = ledger.record(**{**args, "observed_at": "2026-12-21T00:05:00+00:00"})
    assert first == replay
    second_instance = PostgreSQLAgentEvaluationLedger(
        url,
        evidence_verifier=lambda evidence: evidence["evidence_ref"].startswith(
            ("task://", "ci://", "mock://")
        ),
    )
    try:
        report = second_instance.report("coder")
        assert report["verified_samples"] == 1
        assert report["successes"] == 1
    finally:
        second_instance.close()


def test_postgres_ledger_rejects_conflicting_id_replay(pg_ledger):
    ledger, _ = pg_ledger
    ledger.record(
        agent_id="coder", source="production_task", passed=True,
        verified=True, evidence_ref="task://one", record_id="immutable-id",
    )
    with pytest.raises(ValueError, match="different evidence"):
        ledger.record(
            agent_id="coder", source="production_task", passed=False,
            verified=True, evidence_ref="task://one", record_id="immutable-id",
        )


def test_postgres_ledger_is_append_only_for_update_delete_and_truncate(pg_ledger):
    ledger, _ = pg_ledger
    ledger.record(
        agent_id="tester", source="integration_test", passed=True,
        verified=True, evidence_ref="ci://success/1", record_id="ci-1",
    )
    for statement in (
        "UPDATE geolink_agent_evaluation_evidence SET passed = FALSE WHERE record_id = 'ci-1'",
        "DELETE FROM geolink_agent_evaluation_evidence WHERE record_id = 'ci-1'",
        "TRUNCATE geolink_agent_evaluation_evidence",
    ):
        with pytest.raises(DBAPIError):
            with ledger.engine.begin() as conn:
                conn.execute(text(statement))
    assert ledger.report("tester")["verified_samples"] == 1


def test_postgres_ledger_keeps_negative_and_mock_evidence_distinct(pg_ledger):
    ledger, _ = pg_ledger
    ledger.record(
        agent_id="reviewer", source="production_task", passed=True,
        verified=True, evidence_ref="task://ok/1", record_id="ok-1",
    )
    ledger.record(
        agent_id="reviewer", source="integration_test", passed=False,
        verified=True, evidence_ref="ci://failure/1", record_id="fail-1",
    )
    ledger.record(
        agent_id="reviewer", source="mock_simulation", passed=True,
        verified=True, evidence_ref="mock://drill/1", record_id="mock-1",
    )
    report = ledger.report("reviewer")
    assert report["verified_samples"] == 2
    assert report["successes"] == 1
    assert report["failures"] == 1
    assert report["mock_records_excluded"] == 1
    assert ledger.promotion_decision("reviewer")["eligible_for_review"] is False


def test_factory_uses_memory_without_explicit_database_url(monkeypatch):
    from postgres_agent_evaluation import create_agent_evaluation_ledger_from_environment
    from agent_evaluation import AgentEvaluationLedger

    monkeypatch.delenv("GEOLINK_AGENT_EVALUATION_DATABASE_URL", raising=False)
    assert isinstance(create_agent_evaluation_ledger_from_environment(), AgentEvaluationLedger)



def test_postgres_ledger_rejects_verified_records_without_independent_verifier(pg_ledger):
    ledger, _ = pg_ledger
    unverified_writer = PostgreSQLAgentEvaluationLedger(
        ledger.engine.url.render_as_string(hide_password=False),
        engine=ledger.engine,
    )
    with pytest.raises(ValueError, match="independent evidence_verifier"):
        unverified_writer.record(
            agent_id="coder", source="production_task", passed=True,
            verified=True, evidence_ref="task://unverified/1",
            record_id="missing-verifier",
        )
