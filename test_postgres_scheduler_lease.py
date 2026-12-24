"""PostgreSQL scheduler lease tests use an isolated disposable schema."""
import os
import threading
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from postgres_scheduler_lease import PostgreSQLSchedulerLeaseStore


@pytest.fixture
def scheduler_leases():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_scheduler_test_" + uuid.uuid4().hex[:12]
    parsed = make_url(url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    admin = create_engine(parsed, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped = parsed.set(query=query)
    store = PostgreSQLSchedulerLeaseStore(scoped.render_as_string(hide_password=False))
    try:
        yield store
    finally:
        store.close()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_scheduler_lease_schema_matches_institutional_canonical_contract(scheduler_leases):
    with scheduler_leases.engine.connect() as conn:
        columns = conn.execute(text("""
            SELECT column_name, is_nullable
            FROM information_schema.columns
            WHERE table_schema=current_schema()
              AND table_name='geolink_scheduler_leases'
        """)).all()
    observed = {name: nullable for name, nullable in columns}
    assert set(observed) == {
        "scheduler_name", "owner_id", "fencing_generation",
        "lease_expires_at", "updated_at",
    }
    assert observed["owner_id"] == "NO"
    assert observed["lease_expires_at"] == "NO"
    assert observed["updated_at"] == "NO"


def test_scheduler_lease_has_single_active_owner(scheduler_leases):
    first = scheduler_leases.acquire("planner", "host-a", lease_seconds=60)
    assert first is not None
    assert first["fencing_generation"] == 1
    assert scheduler_leases.acquire("planner", "host-b", lease_seconds=60) is None
    assert scheduler_leases.is_current("planner", "host-a", 1)


def test_scheduler_lease_renew_and_release_require_owner_and_generation(scheduler_leases):
    lease = scheduler_leases.acquire("planner", "host-a", lease_seconds=60)
    assert lease is not None
    assert scheduler_leases.renew("planner", "host-b", lease["fencing_generation"]) is None
    renewed = scheduler_leases.renew(
        "planner", "host-a", lease["fencing_generation"], lease_seconds=90
    )
    assert renewed is not None
    assert renewed["lease_expires_at"] == renewed["lease_until"]
    assert scheduler_leases.release("planner", "host-b", lease["fencing_generation"]) is False
    assert scheduler_leases.release("planner", "host-a", lease["fencing_generation"]) is True
    assert not scheduler_leases.is_current("planner", "host-a", lease["fencing_generation"])


def test_reacquire_increments_fencing_generation(scheduler_leases):
    first = scheduler_leases.acquire("planner", "host-a", lease_seconds=60)
    assert first is not None
    assert scheduler_leases.release("planner", "host-a", first["fencing_generation"])
    second = scheduler_leases.acquire("planner", "host-b", lease_seconds=60)
    assert second is not None
    assert second["fencing_generation"] == first["fencing_generation"] + 1
    assert scheduler_leases.renew("planner", "host-a", first["fencing_generation"]) is None


def test_same_owner_reacquisition_after_expiry_advances_generation(scheduler_leases):
    first = scheduler_leases.acquire("planner", "same-host", lease_seconds=1)
    assert first is not None
    import time
    time.sleep(1.1)
    second = scheduler_leases.acquire("planner", "same-host", lease_seconds=30)
    assert second is not None
    assert second["fencing_generation"] == first["fencing_generation"] + 1
    assert not scheduler_leases.is_current("planner", "same-host", first["fencing_generation"])


def test_concurrent_scheduler_acquisition_grants_one_owner(scheduler_leases):
    barrier = threading.Barrier(8)
    outcomes = []
    lock = threading.Lock()

    def contender(index):
        barrier.wait()
        result = scheduler_leases.acquire("planner", f"host-{index}", lease_seconds=60)
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=contender, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    winners = [item for item in outcomes if item is not None]
    assert len(winners) == 1
    assert len({item["fencing_generation"] for item in winners}) == 1


def test_institutional_lease_compatibility_methods_delegate(scheduler_leases):
    lease = scheduler_leases.acquire_scheduler_lease(
        scheduler_name="planner-compat", owner_id="host-a", lease_seconds=30,
    )
    assert lease is not None
    generation = lease["fencing_generation"]
    assert lease["lease_expires_at"] == lease["lease_until"]
    assert scheduler_leases.renew_scheduler_lease(
        scheduler_name="planner-compat", owner_id="host-a",
        fencing_generation=generation, lease_seconds=45,
    )
    assert not scheduler_leases.renew_scheduler_lease(
        scheduler_name="planner-compat", owner_id="host-b",
        fencing_generation=generation,
    )
    assert scheduler_leases.release_scheduler_lease(
        scheduler_name="planner-compat", owner_id="host-a",
        fencing_generation=generation,
    )
    # A repeated release is harmless while the same generation remains current.
    assert scheduler_leases.release_scheduler_lease(
        scheduler_name="planner-compat", owner_id="host-a",
        fencing_generation=generation,
    )
    replacement = scheduler_leases.acquire_scheduler_lease(
        scheduler_name="planner-compat", owner_id="host-b", lease_seconds=30,
    )
    assert replacement is not None
    assert replacement["fencing_generation"] == generation + 1
    assert not scheduler_leases.release_scheduler_lease(
        scheduler_name="planner-compat", owner_id="host-a",
        fencing_generation=generation,
    )


def test_scheduler_lease_validates_identifiers_and_generation(scheduler_leases):
    with pytest.raises(ValueError):
        scheduler_leases.acquire("../planner", "host-a")
    with pytest.raises(ValueError):
        scheduler_leases.acquire("planner", "host-a", lease_seconds=float("nan"))
    with pytest.raises(ValueError):
        scheduler_leases.acquire("planner", "host-a", lease_seconds=0.5)
    with pytest.raises(ValueError):
        scheduler_leases.acquire("planner", "host-a", lease_seconds=301)
    # The shared contract accepts both inclusive boundaries without clamping.
    assert scheduler_leases.acquire("planner", "host-a", lease_seconds=300) is not None
    with pytest.raises(ValueError):
        scheduler_leases.is_current("planner", "host-a", 0)



def test_injected_shared_engine_is_not_disposed_by_store_close(scheduler_leases):
    shared_engine = scheduler_leases.engine
    url = shared_engine.url.render_as_string(hide_password=False)
    secondary = PostgreSQLSchedulerLeaseStore(url, engine=shared_engine)
    secondary.close()
    with shared_engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar_one() == 1



def test_same_owner_cannot_reacquire_an_unexpired_lease(scheduler_leases):
    first = scheduler_leases.acquire("planner", "same-host", lease_seconds=60)
    assert first is not None
    assert scheduler_leases.acquire("planner", "same-host", lease_seconds=60) is None
    assert scheduler_leases.is_current("planner", "same-host", first["fencing_generation"])

def test_expired_current_generation_release_is_idempotent(scheduler_leases):
    lease = scheduler_leases.acquire("planner", "host-a", lease_seconds=60)
    assert lease is not None
    generation = lease["fencing_generation"]
    with scheduler_leases.engine.begin() as conn:
        conn.execute(text("""
            UPDATE geolink_scheduler_leases
            SET lease_expires_at=clock_timestamp() - INTERVAL '1 second'
            WHERE scheduler_name='planner'
              AND owner_id='host-a'
              AND fencing_generation=:generation
        """), {"generation": generation})

    # The exact expired generation is already released, so retries succeed.
    assert scheduler_leases.release("planner", "host-a", generation) is True
    assert scheduler_leases.release("planner", "host-a", generation) is True

    successor = scheduler_leases.acquire("planner", "host-b", lease_seconds=60)
    assert successor is not None
    assert successor["fencing_generation"] == generation + 1
    # Idempotency must never let the old generation release its successor.
    assert scheduler_leases.release("planner", "host-a", generation) is False
    assert scheduler_leases.is_current("planner", "host-b", successor["fencing_generation"])
