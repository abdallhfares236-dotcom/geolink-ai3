"""PostgreSQL integration tests for the shared institutional state store."""
import os
import threading
import time
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from postgres_institutional_state import (
    InstitutionalStateConflict,
    PostgreSQLInstitutionalStateStore,
)


@pytest.fixture
def state_store():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_state_" + uuid.uuid4().hex[:12]
    parsed = make_url(url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    admin = create_engine(parsed, future=True)
    with admin.begin() as conn:
        conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query)
    store = PostgreSQLInstitutionalStateStore(
        scoped_url.render_as_string(hide_password=False)
    )
    try:
        yield store
    finally:
        store.close()
        with admin.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        admin.dispose()


def create_goal(store, *, goal_id="goal-alpha"):
    return store.create_goal(
        goal_id=goal_id,
        objective="Build a resilient research workflow",
        team_id="research-team",
        run_id=f"{goal_id}-r1",
        plan={"team_id": "research-team", "steps": [{"step_id": "research"}]},
        event_id=f"{goal_id}-created",
    )


def test_create_goal_persists_plan_and_atomic_event(state_store):
    result = create_goal(state_store)
    assert result["goal_id"] == "goal-alpha"
    assert result["active_revision"] == 1
    assert result["plan_json"]["steps"][0]["step_id"] == "research"
    events = state_store.list_events("goal-alpha")
    assert len(events) == 1
    assert events[0]["event_type"] == "goal_created"


def test_duplicate_goal_id_is_rejected(state_store):
    create_goal(state_store)
    with pytest.raises(InstitutionalStateConflict, match="already exists"):
        create_goal(state_store)


def test_publish_revision_uses_compare_and_swap(state_store):
    create_goal(state_store)
    lease = state_store.acquire_scheduler_lease(
        scheduler_name="planner", owner_id="planner-host", lease_seconds=30,
    )
    result = state_store.publish_revision(
        goal_id="goal-alpha", expected_revision=1, run_id="goal-alpha-r2",
        plan={"steps": [{"step_id": "new"}]}, status="pending",
        event_id="goal-alpha-replanned", details={"reason": "new evidence"},
        scheduler_name="planner", scheduler_owner_id="planner-host",
        fencing_generation=lease["fencing_generation"],
    )
    assert result["active_revision"] == 2
    assert result["version"] == 2
    assert result["plan_json"]["steps"][0]["step_id"] == "new"
    assert [event["revision"] for event in state_store.list_events("goal-alpha")] == [1, 2]


def test_concurrent_revision_writers_only_one_wins(state_store):
    create_goal(state_store)
    lease = state_store.acquire_scheduler_lease(
        scheduler_name="planner", owner_id="planner-host", lease_seconds=30,
    )
    barrier = threading.Barrier(2)
    outcomes = []
    lock = threading.Lock()

    def publish(index):
        barrier.wait(timeout=5)
        try:
            state_store.publish_revision(
                goal_id="goal-alpha", expected_revision=1,
                run_id=f"goal-alpha-r2-{index}",
                plan={"steps": [{"step_id": f"step-{index}"}]},
                status="pending", event_id=f"event-{index}",
                scheduler_name="planner", scheduler_owner_id="planner-host",
                fencing_generation=lease["fencing_generation"],
            )
            outcome = "published"
        except InstitutionalStateConflict:
            outcome = "conflict"
        with lock:
            outcomes.append(outcome)

    threads = [threading.Thread(target=publish, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert sorted(outcomes) == ["conflict", "published"]
    assert state_store.get_goal("goal-alpha")["active_revision"] == 2


def test_event_id_is_idempotent_but_content_conflicts_fail(state_store):
    create_goal(state_store)
    details = {"decision": "verified"}
    state_store.append_event(
        event_id="same-event", goal_id="goal-alpha", revision=1,
        event_type="verification_passed", details=details,
    )
    state_store.append_event(
        event_id="same-event", goal_id="goal-alpha", revision=1,
        event_type="verification_passed", details=details,
    )
    with pytest.raises(InstitutionalStateConflict, match="different content"):
        state_store.append_event(
            event_id="same-event", goal_id="goal-alpha", revision=1,
            event_type="verification_failed", details=details,
        )
    assert len(state_store.list_events("goal-alpha")) == 2


def test_secret_like_plan_fields_are_rejected(state_store):
    with pytest.raises(ValueError, match="credential-like"):
        state_store.create_goal(
            goal_id="goal-secret", objective="Never persist credentials",
            team_id="research-team", run_id="goal-secret-r1",
            plan={"steps": [], "api_key": "not-a-real-key"},
            event_id="goal-secret-created",
        )


def test_scheduler_lease_fences_new_owner_and_stale_renewal(state_store):
    first = state_store.acquire_scheduler_lease(
        scheduler_name="planner", owner_id="host-a", lease_seconds=30,
    )
    assert first["fencing_generation"] == 1
    assert state_store.acquire_scheduler_lease(
        scheduler_name="planner", owner_id="host-b", lease_seconds=30,
    ) is None
    assert state_store.renew_scheduler_lease(
        scheduler_name="planner", owner_id="host-a",
        fencing_generation=first["fencing_generation"], lease_seconds=30,
    )
    assert state_store.release_scheduler_lease(
        scheduler_name="planner", owner_id="host-a",
        fencing_generation=first["fencing_generation"],
    )
    second = state_store.acquire_scheduler_lease(
        scheduler_name="planner", owner_id="host-b", lease_seconds=30,
    )
    assert second["fencing_generation"] == 2
    assert not state_store.renew_scheduler_lease(
        scheduler_name="planner", owner_id="host-a",
        fencing_generation=first["fencing_generation"],
    )


def test_active_scheduler_lease_cannot_be_reacquired_by_same_owner(state_store):
    first = state_store.acquire_scheduler_lease(
        scheduler_name="planner-same-owner", owner_id="host-a", lease_seconds=30,
    )
    assert first is not None
    assert state_store.acquire_scheduler_lease(
        scheduler_name="planner-same-owner", owner_id="host-a", lease_seconds=30,
    ) is None
    assert state_store.renew_scheduler_lease(
        scheduler_name="planner-same-owner", owner_id="host-a",
        fencing_generation=first["fencing_generation"], lease_seconds=30,
    )
    assert state_store.release_scheduler_lease(
        scheduler_name="planner-same-owner", owner_id="host-a",
        fencing_generation=first["fencing_generation"],
    )
    reacquired = state_store.acquire_scheduler_lease(
        scheduler_name="planner-same-owner", owner_id="host-a", lease_seconds=30,
    )
    assert reacquired is not None
    assert reacquired["fencing_generation"] == first["fencing_generation"] + 1


def test_expired_scheduler_lease_increments_fencing_generation_even_same_owner(state_store):
    first = state_store.acquire_scheduler_lease(
        scheduler_name="planner", owner_id="host-a", lease_seconds=1,
    )
    time.sleep(1.1)
    second = state_store.acquire_scheduler_lease(
        scheduler_name="planner", owner_id="host-a", lease_seconds=30,
    )
    assert second["fencing_generation"] == first["fencing_generation"] + 1
    assert not state_store.renew_scheduler_lease(
        scheduler_name="planner", owner_id="host-a",
        fencing_generation=first["fencing_generation"],
    )


def test_outbox_is_idempotent_and_requires_current_fenced_claim(state_store):
    payload = {"goal_id": "goal-alpha", "revision": 1}
    assert state_store.enqueue_outbox(
        event_id="outbox-1", aggregate_id="goal-alpha",
        event_type="plan_ready", payload=payload,
    )
    assert not state_store.enqueue_outbox(
        event_id="outbox-1", aggregate_id="goal-alpha",
        event_type="plan_ready", payload=payload,
    )
    with pytest.raises(InstitutionalStateConflict, match="different content"):
        state_store.enqueue_outbox(
            event_id="outbox-1", aggregate_id="goal-alpha",
            event_type="plan_ready", payload={"goal_id": "other"},
        )
    first = state_store.claim_outbox(owner_id="dispatcher-a", limit=1, lease_seconds=1)
    assert len(first) == 1
    assert first[0]["payload_json"] == payload
    assert not state_store.mark_outbox_delivered(
        event_id="outbox-1", owner_id="dispatcher-b",
        lock_generation=first[0]["lock_generation"],
    )
    time.sleep(1.1)
    second = state_store.claim_outbox(owner_id="dispatcher-b", limit=1, lease_seconds=30)
    assert len(second) == 1
    assert second[0]["lock_generation"] == first[0]["lock_generation"] + 1
    assert not state_store.mark_outbox_delivered(
        event_id="outbox-1", owner_id="dispatcher-a",
        lock_generation=first[0]["lock_generation"],
    )
    assert state_store.mark_outbox_delivered(
        event_id="outbox-1", owner_id="dispatcher-b",
        lock_generation=second[0]["lock_generation"],
    )
    assert state_store.claim_outbox(owner_id="dispatcher-c") == []


def test_outbox_claims_are_disjoint_under_concurrency(state_store):
    for index in range(8):
        state_store.enqueue_outbox(
            event_id=f"event-{index}", aggregate_id="aggregate",
            event_type="work_ready", payload={"index": index},
        )
    barrier = threading.Barrier(2)
    results = []
    lock = threading.Lock()

    def claim(owner):
        barrier.wait(timeout=5)
        batch = state_store.claim_outbox(owner_id=owner, limit=4)
        with lock:
            results.extend(item["event_id"] for item in batch)

    threads = [
        threading.Thread(target=claim, args=("dispatcher-a",)),
        threading.Thread(target=claim, args=("dispatcher-b",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert len(results) == 8
    assert len(set(results)) == 8


def test_stale_scheduler_cannot_publish_plan_revision(state_store):
    create_goal(state_store)
    old = state_store.acquire_scheduler_lease(
        scheduler_name="planner", owner_id="old-host", lease_seconds=1,
    )
    time.sleep(1.1)
    current = state_store.acquire_scheduler_lease(
        scheduler_name="planner", owner_id="new-host", lease_seconds=30,
    )
    with pytest.raises(InstitutionalStateConflict, match="lease is missing or stale"):
        state_store.publish_revision(
            goal_id="goal-alpha", expected_revision=1, run_id="goal-alpha-stale-r2",
            plan={"steps": [{"step_id": "stale"}]}, status="pending",
            event_id="stale-event", scheduler_name="planner",
            scheduler_owner_id="old-host", fencing_generation=old["fencing_generation"],
        )
    result = state_store.publish_revision(
        goal_id="goal-alpha", expected_revision=1, run_id="goal-alpha-current-r2",
        plan={"steps": [{"step_id": "current"}]}, status="pending",
        event_id="current-event", scheduler_name="planner",
        scheduler_owner_id="new-host", fencing_generation=current["fencing_generation"],
    )
    assert result["active_revision"] == 2


def test_concurrent_duplicate_event_appends_converge(state_store):
    create_goal(state_store)
    barrier = threading.Barrier(2)
    outcomes = []
    lock = threading.Lock()

    def append():
        barrier.wait(timeout=5)
        state_store.append_event(
            event_id="shared-event", goal_id="goal-alpha", revision=1,
            event_type="shared_observation", details={"source": "worker"},
        )
        with lock:
            outcomes.append("ok")

    threads = [threading.Thread(target=append) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert outcomes == ["ok", "ok"]
    assert len([event for event in state_store.list_events("goal-alpha")
                if event["event_id"] == "shared-event"]) == 1


def test_record_plan_dispatch_atomically_persists_mapping_status_event_and_outbox(state_store):
    create_goal(state_store)
    lease = state_store.acquire_scheduler_lease(
        scheduler_name="planner-dispatch", owner_id="planner-host", lease_seconds=30,
    )
    state_store.record_plan_dispatch(
        goal_id="goal-alpha", revision=1,
        jobs=[{"step_id": "research", "job_id": "job-research"}],
        status="queued", event_id="dispatch-event-1",
        details={"status": "queued", "enqueued_count": 1},
        scheduler_name="planner-dispatch", scheduler_owner_id="planner-host",
        fencing_generation=lease["fencing_generation"],
    )
    assert state_store.get_plan_jobs("goal-alpha", 1) == [
        {"goal_id": "goal-alpha", "revision": 1, "step_id": "research", "job_id": "job-research"}
    ]
    assert state_store.get_goal("goal-alpha")["status"] == "queued"
    events = state_store.list_events("goal-alpha")
    assert [event["event_id"] for event in events].count("dispatch-event-1") == 1
    claimed = state_store.claim_outbox(owner_id="dispatcher", limit=10)
    assert len(claimed) == 1
    assert claimed[0]["event_id"] == "dispatch-event-1"
    assert claimed[0]["payload_json"]["jobs"] == [
        {"step_id": "research", "job_id": "job-research"}
    ]


def test_record_plan_dispatch_rolls_back_when_outbox_insert_fails(state_store, monkeypatch):
    create_goal(state_store)
    lease = state_store.acquire_scheduler_lease(
        scheduler_name="planner-dispatch-rollback", owner_id="planner-host", lease_seconds=30,
    )

    def fail_outbox(*args, **kwargs):
        raise RuntimeError("simulated outbox insert failure")

    monkeypatch.setattr(
        PostgreSQLInstitutionalStateStore, "_insert_outbox", staticmethod(fail_outbox)
    )
    with pytest.raises(RuntimeError, match="simulated outbox insert failure"):
        state_store.record_plan_dispatch(
            goal_id="goal-alpha", revision=1,
            jobs=[{"step_id": "research", "job_id": "job-rollback"}],
            status="queued", event_id="dispatch-rollback",
            details={"status": "queued", "enqueued_count": 1},
            scheduler_name="planner-dispatch-rollback", scheduler_owner_id="planner-host",
            fencing_generation=lease["fencing_generation"],
        )
    assert state_store.get_plan_jobs("goal-alpha", 1) == []
    assert state_store.get_goal("goal-alpha")["status"] == "pending"
    assert [event["event_type"] for event in state_store.list_events("goal-alpha")] == ["goal_created"]
    assert state_store.claim_outbox(owner_id="dispatcher", limit=10) == []
