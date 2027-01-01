from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, text

from postgres_workforce_readiness import PostgreSQLWorkforceReadinessAdapters
from workforce_lifecycle import WorkforceLifecycleStore
from worker_runtime import WorkerDefinition, WorkerRegistry


NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)


def make_database():
    engine = create_engine("sqlite:///:memory:", future=True)
    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TABLE geolink_workforce_proposals (
                proposal_id VARCHAR(160) PRIMARY KEY,
                content_hash VARCHAR(64) NOT NULL,
                proposal_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """))
        connection.execute(text("""
            CREATE TABLE geolink_agent_evaluation_evidence (
                record_id VARCHAR(200) PRIMARY KEY,
                agent_id VARCHAR(120) NOT NULL,
                source VARCHAR(40) NOT NULL,
                passed BOOLEAN NOT NULL,
                verified BOOLEAN NOT NULL,
                evidence_ref TEXT NOT NULL,
                observed_at TEXT NOT NULL
            )
        """))
        connection.execute(text("""
            CREATE TABLE geolink_worker_presence (
                instance_id VARCHAR(36) PRIMARY KEY,
                worker_id VARCHAR(120) NOT NULL,
                hostname VARCHAR(255) NOT NULL,
                role VARCHAR(80) NOT NULL,
                model_provider VARCHAR(64) NOT NULL,
                task_types_json TEXT NOT NULL,
                capabilities_json TEXT NOT NULL,
                status VARCHAR(16) NOT NULL,
                started_at FLOAT NOT NULL,
                last_seen_at FLOAT NOT NULL,
                lease_expires_at FLOAT NOT NULL
            )
        """))
        connection.execute(text("""
            INSERT INTO geolink_workforce_proposals
                (proposal_id, content_hash, proposal_json, created_at)
            VALUES ('proposal-research-1', 'hash', '{"worker_id":"research_worker"}', '2027-01-01')
        """))
        for index in range(8):
            connection.execute(text("""
                INSERT INTO geolink_agent_evaluation_evidence
                    (record_id, agent_id, source, passed, verified, evidence_ref, observed_at)
                VALUES (:record_id, 'research_worker', 'production_task', TRUE, TRUE,
                        :evidence_ref, :observed_at)
            """), {
                "record_id": f"production-{index}",
                "evidence_ref": f"task-evidence-{index}",
                "observed_at": (NOW + timedelta(seconds=index)).isoformat(),
            })
        connection.execute(text("""
            INSERT INTO geolink_agent_evaluation_evidence
                (record_id, agent_id, source, passed, verified, evidence_ref, observed_at)
            VALUES ('test-evidence-1', 'research_worker', 'integration_test', TRUE, TRUE,
                    'ci://verified-test-1', :observed_at)
        """), {"observed_at": (NOW + timedelta(seconds=10)).isoformat()})
        connection.execute(text("""
            INSERT INTO geolink_worker_presence
                (instance_id, worker_id, hostname, role, model_provider,
                 task_types_json, capabilities_json, status, started_at,
                 last_seen_at, lease_expires_at)
            VALUES ('00000000-0000-0000-0000-000000000001',
                    'research_worker', 'worker-1', 'researcher', 'mock',
                    '["ai.task.research"]', '["source_synthesis"]', 'online',
                    :now_epoch, :now_epoch, :lease_expires_at)
        """), {"now_epoch": NOW.timestamp(), "lease_expires_at": NOW.timestamp() + 300})
    lifecycle = WorkforceLifecycleStore(
        engine,
        approval_verifier=lambda receipt, proposal_id, action: {
            "actor_id": "reviewer-1", "receipt_id": "receipt-1"
        },
        staging_evidence_verifier=lambda details: True,
    )
    lifecycle.create_schema()
    lifecycle.record_decision(
        proposal_id="proposal-research-1",
        event_id="approve-research-1",
        action="approve_staging",
        approval_receipt={"signed": "test-receipt"},
        details={
            "evaluation_passed": True,
            "security_review_passed": True,
            "license_verified": True,
            "sandbox_tests_passed": True,
        },
    )
    return engine, lifecycle


def make_registry():
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition(
            worker_id="research_worker",
            name="Research worker",
            role="researcher",
            task_types=("ai.task.research",),
            capabilities=("source_synthesis",),
            model_provider="mock",
        ),
        lambda payload, context: {"summary": "trusted"},
    )
    return registry


def test_postgres_adapters_compose_authoritative_evidence_and_exact_approval():
    engine, lifecycle = make_database()
    approval_calls = []

    def verify_approval(task_id, worker_id, task_type):
        approval_calls.append((task_id, worker_id, task_type))
        return task_id == "task-1" and worker_id == "research_worker" and task_type == "ai.task.research"

    adapters = PostgreSQLWorkforceReadinessAdapters(
        engine,
        lifecycle,
        lambda worker_id: "proposal-research-1",
        verify_approval,
    )
    report = adapters.evaluation_report("research_worker")
    assert report["verified_samples"] == 9
    assert report["verified_test_records"] == 1
    assert report["failed_test_records"] == 0

    gate = adapters.create_gate(make_registry())
    result = gate.assess(
        worker_id="research_worker",
        task_id="task-1",
        task_type="ai.task.research",
        now=NOW,
    )

    assert result["status"] == "ready"
    assert result["evidence"]["lifecycle_chain_valid"] is True
    assert result["evidence"]["approval_verified"] is True
    assert result["dispatch_performed"] is False
    assert approval_calls == [("task-1", "research_worker", "ai.task.research")]
    engine.dispose()


def test_postgres_adapters_fail_closed_when_no_live_presence_exists():
    engine, lifecycle = make_database()
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM geolink_worker_presence"))
    adapters = PostgreSQLWorkforceReadinessAdapters(
        engine, lifecycle, lambda worker_id: "proposal-research-1", lambda *_: True
    )
    result = adapters.create_gate(make_registry()).assess(
        worker_id="research_worker",
        task_id="task-2",
        task_type="ai.task.research",
        now=NOW,
    )
    assert result["status"] == "blocked"
    assert "worker_presence_unavailable" in result["blockers"]
    assert "exact_task_scoped_approval_missing_or_invalid" in result["blockers"]
    engine.dispose()


def test_postgres_adapters_fail_closed_when_lifecycle_proposal_is_unmapped():
    engine, lifecycle = make_database()
    adapters = PostgreSQLWorkforceReadinessAdapters(
        engine, lifecycle, lambda worker_id: None, lambda *_: True
    )
    result = adapters.create_gate(make_registry()).assess(
        worker_id="research_worker",
        task_id="task-3",
        task_type="ai.task.research",
        now=NOW,
    )
    assert result["status"] == "blocked"
    assert "workforce_lifecycle_unavailable" in result["blockers"]
    engine.dispose()


def test_adapter_construction_does_not_initialize_or_mutate_schema():
    engine = create_engine("sqlite:///:memory:", future=True)
    lifecycle = WorkforceLifecycleStore(engine)
    adapters = PostgreSQLWorkforceReadinessAdapters(
        engine, lifecycle, lambda worker_id: None, lambda *_: False
    )
    assert adapters.engine is engine
    with engine.connect() as connection:
        tables = connection.execute(text("""
            SELECT name FROM sqlite_master WHERE type='table'
        """)).scalars().all()
    assert tables == []
    engine.dispose()
