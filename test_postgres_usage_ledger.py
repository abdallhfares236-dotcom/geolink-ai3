"""PostgreSQL integration tests require a dedicated disposable database."""
import os
import threading
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from postgres_usage_ledger import PostgreSQLUsageLedger
from usage_ledger import UsageLedgerError


@pytest.fixture
def pg_usage_ledger():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_usage_test_" + uuid.uuid4().hex[:12]
    parsed = make_url(url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    admin = create_engine(parsed, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped = parsed.set(query=query)
    ledger = PostgreSQLUsageLedger(scoped.render_as_string(hide_password=False))
    try:
        yield ledger
    finally:
        ledger.close()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_postgres_usage_records_tokens_without_inventing_cost(pg_usage_ledger):
    event = pg_usage_ledger.record(
        event_id="event-1", task_id="task-1", provider="gemini",
        model="test-model", input_tokens=12, output_tokens=8, latency_ms=45.5,
    )
    assert event["total_tokens"] == 20
    assert event["estimated_cost"] is None
    assert event["is_mock"] is False


def test_postgres_usage_identical_replay_is_idempotent(pg_usage_ledger):
    args = dict(event_id="same-event", provider="mock", is_mock=True, input_tokens=3)
    first = pg_usage_ledger.record(**args)
    second = pg_usage_ledger.record(**args)
    assert first["event_id"] == second["event_id"]
    assert pg_usage_ledger.summary()["calls"] == 1


def test_postgres_usage_rejects_conflicting_idempotency_replay(pg_usage_ledger):
    pg_usage_ledger.record(event_id="conflict", provider="mock", is_mock=True)
    with pytest.raises(UsageLedgerError):
        pg_usage_ledger.record(event_id="conflict", provider="openai", is_mock=False)


def test_postgres_usage_serializes_concurrent_identical_events(pg_usage_ledger):
    results, errors = [], []
    lock = threading.Lock()

    def record():
        try:
            event = pg_usage_ledger.record(
                event_id="race-event", task_id="race-task", provider="mock",
                input_tokens=4, output_tokens=5, is_mock=True,
            )
            with lock:
                results.append(event["event_id"])
        except Exception as exc:
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=record) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 8
    assert errors == []
    summary = pg_usage_ledger.summary()
    assert summary["calls"] == 1
    assert summary["mock_calls"] == 1
    assert summary["total_tokens"] == 9


@pytest.mark.parametrize("value", [-1, True, 1.5, "10"])
def test_postgres_usage_rejects_invalid_token_counts(pg_usage_ledger, value):
    with pytest.raises(UsageLedgerError):
        pg_usage_ledger.record(event_id="bad", provider="test", input_tokens=value)


def test_postgres_usage_rejects_non_finite_latency(pg_usage_ledger):
    with pytest.raises(UsageLedgerError):
        pg_usage_ledger.record(event_id="bad-latency", provider="test", latency_ms=float("nan"))


def test_postgres_usage_rejects_non_postgres_url():
    with pytest.raises(ValueError):
        PostgreSQLUsageLedger("sqlite:///not-postgres.db")
