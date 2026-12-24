"""Integration tests for PostgreSQL planner leases; uses an isolated disposable schema."""
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from postgres_planner_lease import (
    PostgreSQLPlannerLease, PlannerLeaseLost, PlannerLeaseUnavailable,
)


@pytest.fixture
def pg_lease():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_lease_" + uuid.uuid4().hex[:12]
    parsed = make_url(url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    admin = create_engine(parsed, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query)
    lease = PostgreSQLPlannerLease(scoped_url.render_as_string(hide_password=False))
    try:
        yield lease
    finally:
        lease.close()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_lease_is_exclusive_until_released(pg_lease):
    first = pg_lease.acquire("control-plane", "host-a")
    with pytest.raises(PlannerLeaseUnavailable):
        pg_lease.acquire("control-plane", "host-b")
    assert pg_lease.assert_current("control-plane", "host-a", first["fencing_token"])
    assert pg_lease.release("control-plane", "host-a", first["fencing_token"]) is True
    second = pg_lease.acquire("control-plane", "host-b")
    assert second["fencing_token"] == first["fencing_token"] + 1


def test_expired_lease_takeover_increments_fencing_and_rejects_stale_owner(pg_lease):
    first = pg_lease.acquire("control-plane", "host-a")
    with pg_lease.engine.begin() as conn:
        conn.execute(text("""
            UPDATE geolink_scheduler_leases
            SET lease_expires_at=clock_timestamp() - INTERVAL '1 second'
            WHERE scheduler_name='control-plane'
        """))
    second = pg_lease.acquire("control-plane", "host-b")
    assert second["fencing_token"] > first["fencing_token"]
    assert not pg_lease.assert_current("control-plane", "host-a", first["fencing_token"])
    with pytest.raises(PlannerLeaseLost):
        pg_lease.heartbeat("control-plane", "host-a", first["fencing_token"])
    assert pg_lease.assert_current("control-plane", "host-b", second["fencing_token"])


def test_heartbeat_and_release_require_exact_fencing_token(pg_lease):
    lease = pg_lease.acquire("planner", "host-a", lease_seconds=5)
    renewed = pg_lease.heartbeat("planner", "host-a", lease["fencing_token"], lease_seconds=30)
    assert renewed["expires_at"] > lease["expires_at"]
    assert pg_lease.release("planner", "host-other", lease["fencing_token"]) is False
    assert pg_lease.release("planner", "host-a", lease["fencing_token"]) is True
    assert not pg_lease.assert_current("planner", "host-a", lease["fencing_token"])


@pytest.mark.parametrize("duration", [0, -1, 3601, float("inf"), True])
def test_invalid_lease_duration_is_rejected(pg_lease, duration):
    with pytest.raises(ValueError):
        pg_lease.acquire("planner", "host-a", lease_seconds=duration)



def test_planner_lease_does_not_dispose_injected_shared_engine(pg_lease):
    shared_engine = pg_lease.engine
    url = shared_engine.url.render_as_string(hide_password=False)
    secondary = PostgreSQLPlannerLease(url, engine=shared_engine)
    secondary.close()
    with shared_engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar_one() == 1
