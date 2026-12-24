from __future__ import annotations
import os
from uuid import uuid4
import pytest
from sqlalchemy.exc import DBAPIError
from postgres_skill_effectiveness_store import PostgreSQLSkillEffectivenessStore
from skill_effectiveness_evaluation import evaluate_skill_revision


def make_evaluation():
    baseline = [
        {"case_id": f"case-{i}", "score": 0.5, "passed": True, "verified": True,
         "source": "integration_test", "evidence_ref": f"baseline://{i}"}
        for i in range(8)
    ]
    candidate = [
        {"case_id": f"case-{i}", "score": 0.85, "passed": True, "verified": True,
         "source": "integration_test", "evidence_ref": f"candidate://{i}"}
        for i in range(8)
    ]
    return evaluate_skill_revision(
        benchmark_id="postgres-store-suite", baseline_revision="r1", candidate_revision="r2",
        baseline_fingerprint="a" * 64, candidate_fingerprint="b" * 64,
        baseline_runs=baseline, candidate_runs=candidate,
    )


@pytest.fixture
def store():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    instance = PostgreSQLSkillEffectivenessStore(url)
    yield instance
    instance.close()


def test_postgres_store_persists_and_retrieves_non_activating_evaluation(store):
    evaluation_id = "skill-eval-" + str(uuid4())
    evaluation = make_evaluation()
    saved = store.record(evaluation_id=evaluation_id, evaluation=evaluation)
    assert saved["created"] is True
    loaded = store.get(evaluation_id)
    assert loaded["evaluation"] == evaluation
    assert loaded["evaluation_sha256"] == saved["evaluation_sha256"]
    assert loaded["status"] == "candidate_improved"
    assert loaded["evaluation"]["automatic_promotion"] is False


def test_postgres_store_is_idempotent_and_rejects_conflicting_replay(store):
    evaluation_id = "skill-eval-" + str(uuid4())
    evaluation = make_evaluation()
    first = store.record(evaluation_id=evaluation_id, evaluation=evaluation)
    second = store.record(evaluation_id=evaluation_id, evaluation=evaluation)
    assert first["created"] is True
    assert second["created"] is False
    changed = dict(evaluation, mean_score_delta=0.99)
    with pytest.raises(ValueError, match="conflicts"):
        store.record(evaluation_id=evaluation_id, evaluation=changed)


def test_postgres_store_rejects_activating_or_unreviewed_results(store):
    evaluation = make_evaluation()
    with pytest.raises(ValueError, match="non-activating"):
        store.record(
            evaluation_id="unsafe-" + str(uuid4()),
            evaluation=dict(evaluation, automatic_promotion=True),
        )
    with pytest.raises(ValueError, match="non-activating"):
        store.record(
            evaluation_id="unsafe-" + str(uuid4()),
            evaluation=dict(evaluation, human_review_required=False),
        )


def test_postgres_store_rejects_update_delete_and_truncate(store):
    evaluation_id = "skill-eval-" + str(uuid4())
    store.record(evaluation_id=evaluation_id, evaluation=make_evaluation())
    table = "geolink_skill_effectiveness_evaluations"
    with pytest.raises(DBAPIError):
        with store.engine.begin() as connection:
            connection.exec_driver_sql(
                f"UPDATE {table} SET status='no_measured_improvement' WHERE evaluation_id=%s",
                (evaluation_id,),
            )
    with pytest.raises(DBAPIError):
        with store.engine.begin() as connection:
            connection.exec_driver_sql(
                f"DELETE FROM {table} WHERE evaluation_id=%s", (evaluation_id,)
            )
    with pytest.raises(DBAPIError):
        with store.engine.begin() as connection:
            connection.exec_driver_sql(f"TRUNCATE TABLE {table}")


def test_postgres_store_lists_bounded_recent_evaluations_for_review_inbox(store):
    evaluation_id = "skill-eval-" + str(uuid4())
    evaluation = make_evaluation()
    store.record(evaluation_id=evaluation_id, evaluation=evaluation)
    rows = store.list_recent(limit=10)
    match = next(row for row in rows if row["evaluation_id"] == evaluation_id)
    assert match["evaluation"] == evaluation
    assert match["evaluation_sha256"]
    assert match["benchmark_id"] == "postgres-store-suite"


@pytest.mark.parametrize("limit", [0, 1001, True, "10"])
def test_postgres_store_recent_listing_rejects_invalid_limit(store, limit):
    with pytest.raises(ValueError, match="limit"):
        store.list_recent(limit=limit)
