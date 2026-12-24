"""PostgreSQL integration tests for durable outbox retries and dead letters."""
import os
import time
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from postgres_institutional_state import PostgreSQLInstitutionalStateStore
from postgres_outbox_reliability import PostgreSQLOutboxReliability


@pytest.fixture
def dispatcher():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    parsed = make_url(url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    admin = create_engine(parsed, future=True)
    schema = "geolink_outbox_retry_" + uuid.uuid4().hex[:12]
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped = parsed.set(query=query)
    store = PostgreSQLInstitutionalStateStore(scoped.render_as_string(hide_password=False))
    try:
        yield PostgreSQLOutboxReliability(store), store, admin, schema
    finally:
        store.close()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def enqueue(dispatcher, event_id="outbox-retry-1"):
    reliability, store, _, _ = dispatcher
    assert store.enqueue_outbox(
        event_id=event_id, aggregate_id="goal-alpha",
        event_type="plan_ready", payload={"goal_id": "goal-alpha", "revision": 1},
    )
    return reliability


def test_retry_delay_is_bounded_exponential():
    assert [PostgreSQLOutboxReliability.retry_delay_seconds(i) for i in range(1, 7)] == [
        2, 4, 8, 16, 32, 64
    ]
    assert PostgreSQLOutboxReliability.retry_delay_seconds(20, base_seconds=300, cap_seconds=90) == 90


def test_failed_claim_schedules_retry_and_releases_lease(dispatcher):
    reliability = enqueue(dispatcher)
    claimed = reliability.claim(owner_id="dispatcher-a", limit=1)
    assert len(claimed) == 1
    result = reliability.fail(
        event_id=claimed[0]["event_id"], owner_id="dispatcher-a",
        lock_generation=claimed[0]["lock_generation"], error_code="provider_timeout",
        max_attempts=4, base_delay_seconds=30,
    )
    assert result == {
        "accepted": True, "status": "retry_scheduled",
        "attempts": 1, "retry_after_seconds": 30,
    }
    assert reliability.claim(owner_id="dispatcher-b", limit=1) == []


def test_max_attempts_moves_event_to_dead_letter_and_hides_it_from_claims(dispatcher):
    reliability = enqueue(dispatcher)
    claimed = reliability.claim(owner_id="dispatcher-a", limit=1)[0]
    result = reliability.fail(
        event_id=claimed["event_id"], owner_id="dispatcher-a",
        lock_generation=claimed["lock_generation"], error_code="permanent_rejection",
        max_attempts=1,
    )
    assert result == {"accepted": True, "status": "dead_lettered", "attempts": 1}
    assert reliability.claim(owner_id="dispatcher-b", limit=10) == []
    dead = reliability.list_dead_letters()
    assert len(dead) == 1
    assert dead[0]["event_id"] == claimed["event_id"]
    assert dead[0]["last_error_code"] == "permanent_rejection"
    assert dead[0]["payload_json"] == {"goal_id": "goal-alpha", "revision": 1}


def test_stale_or_expired_claim_cannot_schedule_retry(dispatcher):
    reliability = enqueue(dispatcher)
    claimed = reliability.claim(owner_id="dispatcher-a", limit=1, lease_seconds=1)[0]
    assert not reliability.fail(
        event_id=claimed["event_id"], owner_id="dispatcher-b",
        lock_generation=claimed["lock_generation"], error_code="worker_crash",
    )["accepted"]


def test_dead_letter_requeue_requires_operator_and_writes_audit(dispatcher):
    reliability, store, _, _ = dispatcher
    enqueue(dispatcher)
    claimed = reliability.claim(owner_id="dispatcher-a", limit=1)[0]
    reliability.fail(
        event_id=claimed["event_id"], owner_id="dispatcher-a",
        lock_generation=claimed["lock_generation"], error_code="permanent_rejection",
        max_attempts=1,
    )
    assert reliability.requeue_dead_letter(
        event_id=claimed["event_id"], operator_id="ops-admin", reason_code="review_completed",
    )
    assert reliability.list_dead_letters() == []
    retried = reliability.claim(owner_id="dispatcher-b", limit=1)
    assert len(retried) == 1
    assert retried[0]["attempts"] == 1
    with store.engine.connect() as conn:
        audit = conn.execute(text("""
            SELECT outbox_event_id,operator_id,action,reason_code
            FROM geolink_outbox_operator_events
        """)).mappings().one()
    assert dict(audit) == {
        "outbox_event_id": claimed["event_id"],
        "operator_id": "ops-admin",
        "action": "requeued",
        "reason_code": "review_completed",
    }


def test_error_fields_reject_unbounded_or_secret_like_text(dispatcher):
    reliability = enqueue(dispatcher)
    claimed = reliability.claim(owner_id="dispatcher-a", limit=1)[0]
    with pytest.raises(ValueError, match="machine-readable"):
        reliability.fail(
            event_id=claimed["event_id"], owner_id="dispatcher-a",
            lock_generation=claimed["lock_generation"],
            error_code="provider timeout: Authorization: bearer secret",
        )



def test_expired_final_claim_is_dead_lettered_after_worker_crash(dispatcher):
    reliability = enqueue(dispatcher)
    claimed = reliability.claim(
        owner_id="dispatcher-crashed", limit=1, lease_seconds=1, max_attempts=1,
    )[0]
    assert claimed["attempts"] == 1
    time.sleep(1.1)

    assert reliability.claim(
        owner_id="dispatcher-recovery", limit=1, max_attempts=1,
    ) == []
    dead = reliability.list_dead_letters()
    assert len(dead) == 1
    assert dead[0]["event_id"] == claimed["event_id"]
    assert dead[0]["last_error_code"] == "lease_expired_max_attempts"


def test_operator_replay_audit_is_database_enforced_append_only(dispatcher):
    reliability, store, _, _ = dispatcher
    enqueue(dispatcher)
    claimed = reliability.claim(owner_id="dispatcher-a", limit=1)[0]
    reliability.fail(
        event_id=claimed["event_id"], owner_id="dispatcher-a",
        lock_generation=claimed["lock_generation"],
        error_code="permanent_rejection", max_attempts=1,
    )
    assert reliability.requeue_dead_letter(
        event_id=claimed["event_id"], operator_id="ops-admin",
        reason_code="review_completed",
    )
    with pytest.raises(Exception, match="append-only"):
        with store.engine.begin() as conn:
            conn.execute(text("""
                UPDATE geolink_outbox_operator_events
                SET reason_code='tampered'
                WHERE outbox_event_id=:event_id
            """), {"event_id": claimed["event_id"]})
    with pytest.raises(Exception, match="append-only"):
        with store.engine.begin() as conn:
            conn.execute(text("""
                DELETE FROM geolink_outbox_operator_events
                WHERE outbox_event_id=:event_id
            """), {"event_id": claimed["event_id"]})
