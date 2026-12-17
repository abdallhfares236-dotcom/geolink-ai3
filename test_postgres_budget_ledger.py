"""Integration tests require a dedicated disposable PostgreSQL database."""
import os
import threading
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from budget_ledger import BudgetConflict, BudgetUnavailable
from postgres_budget_ledger import PostgreSQLBudgetLedger


@pytest.fixture
def pg_ledger():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_budget_test_" + uuid.uuid4().hex[:12]
    parsed = make_url(url)
    if parsed.drivername == "postgresql":
        parsed = parsed.set(drivername="postgresql+psycopg")
    admin = create_engine(parsed, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped = parsed.set(query=query)
    ledger = PostgreSQLBudgetLedger(scoped.render_as_string(hide_password=False))
    try:
        yield ledger
    finally:
        ledger.close()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_postgres_ledger_reserves_and_settles_atomically(pg_ledger):
    pg_ledger.configure_budget(scope_type="project", scope_id="project-a",
                               limit_minor=500, currency="USD", policy_ref="policy-a")
    pg_ledger.configure_budget(scope_type="run", scope_id="run-a",
                               limit_minor=300, currency="USD", policy_ref="policy-a")
    reservation = pg_ledger.reserve(
        reservation_id="reserve-a", task_id="task-a",
        scopes={"project": "project-a", "run": "run-a"},
        amount_minor=200, currency="USD", quote_ref="quote-a",
    )
    assert reservation["state"] == "reserved"
    settled = pg_ledger.settle("reserve-a", actual_minor=250, settlement_ref="settle-a")
    assert settled["state"] == "settled_overrun"
    assert pg_ledger.settle("reserve-a", actual_minor=250, settlement_ref="settle-a")["state"] == "settled_overrun"
    assert pg_ledger.summary(scope_type="project", scope_id="project-a")["spent_minor"] == 250


def test_postgres_ledger_rejects_conflicting_idempotency_replay(pg_ledger):
    pg_ledger.configure_budget(scope_type="project", scope_id="project-b",
                               limit_minor=500, currency="USD", policy_ref="policy-b")
    args = dict(reservation_id="reserve-b", task_id="task-b",
                scopes={"project": "project-b"}, amount_minor=100,
                currency="USD", quote_ref="quote-b")
    pg_ledger.reserve(**args)
    with pytest.raises(BudgetConflict):
        pg_ledger.reserve(**{**args, "amount_minor": 200})


def test_postgres_ledger_serializes_concurrent_reservations(pg_ledger):
    pg_ledger.configure_budget(scope_type="project", scope_id="project-c",
                               limit_minor=300, currency="USD", policy_ref="policy-c")
    successes = []
    lock = threading.Lock()

    def reserve(index):
        try:
            result = pg_ledger.reserve(
                reservation_id=f"reserve-c-{index}", task_id=f"task-c-{index}",
                scopes={"project": "project-c"}, amount_minor=100,
                currency="USD", quote_ref=f"quote-c-{index}",
            )
            with lock:
                successes.append(result["reservation_id"])
        except BudgetUnavailable:
            pass

    threads = [threading.Thread(target=reserve, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(successes) == 3
    summary = pg_ledger.summary(scope_type="project", scope_id="project-c")
    assert summary["reserved_minor"] == 300
    assert summary["available_minor"] == 0


def test_postgres_ledger_duplicate_reservation_is_idempotent_under_race(pg_ledger):
    pg_ledger.configure_budget(scope_type="project", scope_id="project-d",
                               limit_minor=100, currency="USD", policy_ref="policy-d")
    results = []
    errors = []
    lock = threading.Lock()

    def reserve():
        try:
            result = pg_ledger.reserve(
                reservation_id="reserve-d", task_id="task-d",
                scopes={"project": "project-d"}, amount_minor=100,
                currency="USD", quote_ref="quote-d",
            )
            with lock:
                results.append(result["reservation_id"])
        except Exception as exc:
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=reserve) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 6
    assert errors == []
    assert pg_ledger.summary(scope_type="project", scope_id="project-d")["reserved_minor"] == 100
