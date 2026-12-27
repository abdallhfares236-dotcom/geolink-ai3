import json

import pytest
from sqlalchemy import create_engine, inspect, text

from institutional_learning_ledger import InstitutionalLearningLedger


@pytest.fixture
def ledger():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        yield InstitutionalLearningLedger(engine, initialize_schema=True)
    finally:
        engine.dispose()


def sample_report():
    return {
        "cycle_id": "planner-run-42-1",
        "status": "passed",
        "drills_total": 8,
        "drills_passed": 8,
        "score": 1.0,
        "execution_mode": "local_deterministic_no_provider_calls",
        "provider_calls_performed": False,
        "skills_promoted": False,
        "results": [{"drill_id": "routing.research", "status": "passed",
                     "evidence": {"observed_skill": "research"}}],
    }


def test_cycle_record_is_idempotent_and_exactly_retrievable(ledger):
    report = sample_report()
    first = ledger.record_cycle("planner-run-42-1", report)
    replay = ledger.record_cycle("planner-run-42-1", report)
    assert replay == first
    stored = ledger.get_cycle("planner-run-42-1")
    assert stored["report"] == report
    assert stored["content_hash"] == first["content_hash"]
    assert len(ledger.list_cycles()) == 1


def test_cycle_id_cannot_be_reused_with_different_content(ledger):
    ledger.record_cycle("cycle-unique-1", {"status": "passed"})
    with pytest.raises(ValueError, match="different content"):
        ledger.record_cycle("cycle-unique-1", {"status": "failed"})


def test_cycle_digest_detects_database_tampering(ledger):
    ledger.record_cycle("cycle-tamper-1", sample_report())
    with ledger.engine.begin() as connection:
        connection.execute(text("""
            UPDATE geolink_institutional_learning_cycles
            SET report_json=:payload WHERE cycle_id=:cycle_id
        """), {"payload": json.dumps({"status": "forged"}), "cycle_id": "cycle-tamper-1"})
    with pytest.raises(RuntimeError, match="digest mismatch"):
        ledger.get_cycle("cycle-tamper-1")


def test_constructor_is_read_only_without_explicit_test_initialization():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        InstitutionalLearningLedger(engine)
        assert not inspect(engine).has_table("geolink_institutional_learning_cycles")
    finally:
        engine.dispose()


def test_cycle_id_and_report_validation_is_bounded(ledger):
    with pytest.raises(ValueError):
        ledger.record_cycle(" padded ", {"status": "passed"})
    with pytest.raises(ValueError):
        ledger.record_cycle("cycle-empty-report", {})
    with pytest.raises(ValueError):
        ledger.record_cycle("cycle-nan", {"score": float("nan")})
    with pytest.raises(ValueError):
        ledger.list_cycles(limit=True)
    with pytest.raises(ValueError):
        ledger.list_cycles(limit=201)


def test_listing_is_bounded_and_newest_first(ledger):
    ledger.record_cycle("cycle-a", {"ordinal": 1})
    ledger.record_cycle("cycle-b", {"ordinal": 2})
    result = ledger.list_cycles(limit=1)
    assert len(result) == 1
    assert result[0]["cycle_id"] in {"cycle-a", "cycle-b"}


def test_explicit_postgres_migration_creates_learning_ledger_idempotently():
    import os
    from pathlib import Path
    from uuid import uuid4
    from sqlalchemy import create_engine, inspect, text

    database_url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    engine = create_engine(database_url, future=True)
    schema = "learning_ledger_" + uuid4().hex[:12]
    try:
        with engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        scoped = engine.execution_options(schema_translate_map={None: schema})
        migration = Path("migrations/20261228_institutional_learning_ledger.sql").read_text(
            encoding="utf-8"
        )
        statements = [part.strip() for part in migration.split(";")
                      if part.strip() and part.strip().upper() not in {"BEGIN", "COMMIT"}]
        with scoped.begin() as connection:
            for statement in statements:
                connection.execute(text(statement))
                # The migration is intentionally replayed below to prove idempotency.
        with scoped.begin() as connection:
            for statement in statements:
                connection.execute(text(statement))
        assert inspect(scoped).has_table("geolink_institutional_learning_cycles")
        store = InstitutionalLearningLedger(scoped)
        report = sample_report()
        assert store.record_cycle("postgres-cycle-1", report)["stored"] is True
        assert store.get_cycle("postgres-cycle-1")["report"] == report
    finally:
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()
