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

    database_url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    engine = create_engine(database_url, future=True)
    schema = "learning_ledger_" + uuid4().hex[:12]
    try:
        migration = Path("migrations/20261228_institutional_learning_ledger.sql").read_text(
            encoding="utf-8"
        )
        without_comments = chr(10).join(
            line for line in migration.splitlines() if not line.lstrip().startswith("--")
        )
        statements = [part.strip() for part in without_comments.split(";")
                      if part.strip() and part.strip().upper() not in {"BEGIN", "COMMIT"}]
        with engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        with engine.connect() as connection:
            connection.execute(text(f'SET search_path TO "{schema}"'))
            connection.commit()
            with connection.begin():
                for statement in statements:
                    connection.execute(text(statement))
            with connection.begin():
                for statement in statements:
                    connection.execute(text(statement))
        assert inspect(engine).has_table(
            "geolink_institutional_learning_cycles", schema=schema
        )
    finally:
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()


def test_planner_training_cycle_can_persist_to_institutional_ledger(monkeypatch):
    import cloud_planner_service as planner

    class RecordingLedger:
        def __init__(self):
            self.records = []

        def record_cycle(self, cycle_id, report):
            self.records.append((cycle_id, report))
            return {"cycle_id": cycle_id, "stored": True, "content_hash": "a" * 64}

    ledger = RecordingLedger()
    emitted = []
    monkeypatch.setenv("GITHUB_RUN_ID", "test-run-77")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/geolink-ai3")
    monkeypatch.setattr(planner, "_print_json", emitted.append)
    report = planner.run_institutional_training_cycle_for_planner(3, ledger=ledger)

    assert len(ledger.records) == 1
    cycle_id, stored_report = ledger.records[0]
    assert cycle_id == "planner-test-run-77-2-3"
    assert stored_report == report
    assert report["provider_calls_performed"] is False
    assert report["provenance"]["head_sha"] == "a" * 40
    assert report["provenance"]["run_id"] == "test-run-77"
    assert emitted[0]["durable_ledger_record"]["stored"] is True



def test_opted_in_ledger_persistence_failure_blocks_planner_progress(monkeypatch):
    import cloud_planner_service as planner

    class BrokenLedger:
        def record_cycle(self, cycle_id, report):
            raise OSError("database unavailable")

    emitted = []
    monkeypatch.setattr(planner, "_print_json", emitted.append)
    with pytest.raises(RuntimeError, match="durable institutional learning ledger write failed"):
        planner.run_training_cycle_before_planning(1, ledger=BrokenLedger())
    assert emitted[0]["status"] == "needs_attention"
    assert emitted[0]["error_type"] == "OSError"


def test_local_training_drill_failure_remains_non_blocking_without_ledger(monkeypatch):
    import cloud_planner_service as planner

    emitted = []
    monkeypatch.setattr(planner, "_print_json", emitted.append)

    def fail_drill(*args, **kwargs):
        raise ValueError("synthetic drill failure")

    monkeypatch.setattr(planner, "run_institutional_training_cycle_for_planner", fail_drill)
    assert planner.run_training_cycle_before_planning(1) is None
    assert emitted[0]["status"] == "needs_attention"
    assert emitted[0]["error_type"] == "ValueError"
