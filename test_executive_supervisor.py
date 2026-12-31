import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from executive_management_store import ExecutiveManagementStore
from executive_management import CapabilityGap, ExecutiveManagementKernel, InstitutionalPolicy
from executive_supervisor import (
    dispatch_cycle_work_items, executive_dispatch_block_reason, gaps_from_diagnostics,
    load_skill_gap_evaluation_reports, supervise_snapshot,
)


class FakeStore:
    def __init__(self):
        self.cycles = {}
        self.proposals = {}

    def record_cycle(self, key, value):
        if key in self.cycles and self.cycles[key] != value:
            raise ValueError("record_id already exists with different content")
        self.cycles[key] = value
        return {"record_id": key, "stored": True}

    def get_workforce_proposal(self, key):
        value = self.proposals.get(key)
        return {"proposal_id": key, "proposal": value} if value is not None else None

    def record_workforce_proposal(self, key, value):
        if key in self.proposals and self.proposals[key] != value:
            raise ValueError("record_id already exists with different content")
        self.proposals[key] = value
        return {"record_id": key, "stored": True}


def test_diagnostics_become_evidence_backed_gaps_and_route_to_directors():
    snapshot = {"failed_workflows": 2, "workflow_runs_observed": 10}
    findings = [{
        "code": "workflow.failures", "severity": "high",
        "cause": "CI failed", "action": "Inspect failing job logs",
    }]
    gaps = gaps_from_diagnostics(snapshot, findings)
    assert len(gaps) == 1
    assert gaps[0].domain == "software"
    assert gaps[0].impact == "high"
    assert "observed:failed_workflows=2" in gaps[0].evidence


@pytest.mark.parametrize(
    ("finding_code", "expected_domain"),
    [
        ("queue.telemetry_unavailable", "runtime"),
        ("workflow.telemetry_unavailable", "runtime"),
    ],
)
def test_telemetry_collection_failures_become_executive_capability_gaps(
    finding_code, expected_domain,
):
    from agent_capability_framework import diagnose_runtime

    snapshot = {
        "queue_telemetry_error": "OperationalError",
        "workflow_telemetry_error": "HTTPError",
    }
    findings = diagnose_runtime(snapshot)
    matching = [finding for finding in findings if finding["code"] == finding_code]
    assert len(matching) == 1
    gaps = gaps_from_diagnostics(snapshot, matching)
    assert len(gaps) == 1
    assert gaps[0].domain == expected_domain
    assert f"diagnostic:{finding_code}" in gaps[0].evidence


def test_no_incident_finding_does_not_invent_workforce_or_gaps():
    gaps = gaps_from_diagnostics({}, [{
        "code": "runtime.no_observed_incident", "severity": "info",
        "cause": "No incident", "action": "Continue monitoring",
    }])
    assert gaps == []


def complete_snapshot(**overrides):
    values = {
        "failed_workflows": 0,
        "idle_worker_cycles": 0,
        "expired_leases": 0,
        "blocked_tasks": 0,
        "failed_queue_tasks": 0,
        "generated_at": 123,
    }
    values.update(overrides)
    return values


def test_supervision_persists_cycle_and_reviewable_staff_proposals():
    store = FakeStore()
    result = supervise_snapshot(
        complete_snapshot(failed_queue_tasks=1),
        cycle_id="run-123-attempt-1",
        store=store,
    )
    assert result["status"] == "recorded"
    assert result["gap_count"] == 1
    assert result["work_item_count"] == 1
    assert result["activation_performed"] is False
    proposal = next(iter(store.proposals.values()))
    assert proposal["status"] == "proposed"
    assert proposal["requires_human_approval"] is True
    assert proposal["activation_performed"] is False


def test_supervision_is_idempotent_for_same_cycle_and_snapshot():
    store = FakeStore()
    snapshot = complete_snapshot(expired_leases=2, generated_at=456)
    first = supervise_snapshot(snapshot, cycle_id="same-run", store=store)
    second = supervise_snapshot(snapshot, cycle_id="same-run", store=store)
    assert first["cycle"] == second["cycle"]
    assert len(store.cycles) == 1
    assert len(store.proposals) == 1


def test_repeated_evidence_does_not_duplicate_workforce_proposals_across_cycles():
    store = FakeStore()
    snapshot = complete_snapshot(failed_queue_tasks=2, generated_at=789)
    first = supervise_snapshot(snapshot, cycle_id="cycle-first", store=store)
    second = supervise_snapshot(snapshot, cycle_id="cycle-second", store=store)
    assert first["gap_count"] == second["gap_count"] == 1
    assert len(store.proposals) == 1
    assert second["workforce_proposals"][0]["existing"] is True


def test_supervision_rejects_unstable_or_invalid_cycle_identifier():
    with pytest.raises(ValueError):
        supervise_snapshot({}, cycle_id="", store=FakeStore())



def test_worker_offline_findings_become_evidence_backed_capability_gaps():
    snapshot = {
        "worker_presence_observed": True,
        "worker_handlers_registered": 6,
        "worker_handlers_online": 0,
        "worker_handlers_stale": 6,
        "worker_runtime_processes_online": 0,
    }
    findings = [{
        "code": "workers.offline", "severity": "high",
        "cause": "Worker handlers are registered, but no runtime process has a fresh heartbeat.",
        "action": "Inspect the worker service and recover the stale runtime.",
    }]
    gaps = gaps_from_diagnostics(snapshot, findings)
    assert len(gaps) == 1
    assert gaps[0].domain == "runtime"
    assert "observed:worker_handlers_registered=6" in gaps[0].evidence
    assert "observed:worker_runtime_processes_online=0" in gaps[0].evidence


def test_telemetry_gap_evidence_ignores_unrelated_changing_counters():
    finding = [{
        "code": "runtime.telemetry_gaps", "severity": "low",
        "cause": "Some operational signals were unavailable: idle_worker_cycles, blocked_tasks",
        "action": "Restore worker telemetry",
    }]
    first = gaps_from_diagnostics(
        {"failed_queue_tasks": 1, "workflow_runs_observed": 10}, finding,
    )
    second = gaps_from_diagnostics(
        {"failed_queue_tasks": 8, "workflow_runs_observed": 30}, finding,
    )
    assert first[0].evidence == second[0].evidence


def test_telemetry_gaps_route_to_operations_director():
    gaps = gaps_from_diagnostics({}, [{
        "code": "runtime.telemetry_gaps", "severity": "high",
        "cause": "Queue telemetry is unavailable",
        "action": "Restore read-only queue telemetry",
    }])
    assert len(gaps) == 1
    assert gaps[0].domain == "runtime"
    cycle = ExecutiveManagementKernel().plan_cycle("Repair telemetry", gaps)
    assert cycle.work_items[0].director == "operations_director"
    assert cycle.work_items[0].specialist == "operations_worker"


def test_executive_work_items_are_enqueued_through_existing_planner_without_model_calls():
    class FakeQueue:
        def __init__(self):
            self.closed = False
        def close(self):
            self.closed = True

    class FakePlanner:
        def __init__(self):
            self.closed = False
            self.calls = []
        def create_goal(self, goal_id, encoded, team_id, builder):
            import json
            self.calls.append((goal_id, json.loads(encoded), team_id, builder))
            return {"status": "created"}
        def close(self):
            self.closed = True

    queue = FakeQueue()
    planner = FakePlanner()
    result = dispatch_cycle_work_items(
        "stable-cycle-001",
        {
            "directive": "Restore the institution's operational readiness",
            "work_items": ({
                "specialist": "operations_worker",
                "objective": "A neutral operational review task",
                "acceptance_criteria": (
                    "identify the root cause",
                    "add a regression test",
                    "persist evidence",
                ),
            },),
        },
        database_url="postgresql+psycopg://user:pass@localhost/geolink",
        runtime_factory=lambda _url: (queue, planner),
    )
    assert result["submitted"] is True
    assert result["provider_calls_performed"] is False
    assert result["worker_processes_started"] is False
    assert result["step_count"] == 1
    assert queue.closed is True
    assert planner.closed is True
    goal_id, payload, team_id, builder = planner.calls[0]
    assert goal_id.startswith("geolink-institution-exec-")
    assert payload["steps"][0]["id"] == "work_01"
    assert payload["steps"][0]["skill_id"] == "operations"
    assert "identify the root cause" in payload["steps"][0]["objective"]
    assert team_id == "cloud_team"
    assert callable(builder)


def test_executive_dispatch_is_idempotent_within_cycle_but_fresh_across_cycles():
    cycle = {
        "directive": "Resolve operational gaps",
        "work_items": [{
            "objective": "Inspect worker queue",
            "acceptance_criteria": ["record evidence"],
        }],
    }
    ids = []

    class Queue:
        def close(self):
            pass

    class Planner:
        def create_goal(self, goal_id, encoded, team_id, builder):
            ids.append(goal_id)
            return {"status": "existing"}

        def close(self):
            pass

    factory = lambda _url: (Queue(), Planner())
    first = dispatch_cycle_work_items(
        "same-cycle", cycle,
        database_url="postgresql+psycopg://user:pass@localhost/geolink",
        runtime_factory=factory,
    )
    replay = dispatch_cycle_work_items(
        "same-cycle", cycle,
        database_url="postgresql+psycopg://user:pass@localhost/geolink",
        runtime_factory=factory,
    )
    next_cycle = dispatch_cycle_work_items(
        "next-cycle", cycle,
        database_url="postgresql+psycopg://user:pass@localhost/geolink",
        runtime_factory=factory,
    )
    assert ids[0] == ids[1]
    assert first["goal_id"] == replay["goal_id"]
    assert ids[2] != ids[0]
    assert next_cycle["goal_id"] != first["goal_id"]
def test_executive_dispatch_does_not_open_runtime_when_there_are_no_work_items():
    def fail_factory(_url):
        raise AssertionError("runtime must not be opened for an empty plan")
    result = dispatch_cycle_work_items(
        "empty-cycle", {"work_items": []},
        database_url="postgresql+psycopg://user:pass@localhost/geolink",
        runtime_factory=fail_factory,
    )
    assert result == {"status": "no_work_items", "submitted": False}


def test_executive_dispatch_requires_cloud_planner_and_worker_presence():
    assert executive_dispatch_block_reason(
        {"worker_presence_observed": True}, planner_enabled=False,
    ) == "cloud_planner_disabled"
    assert executive_dispatch_block_reason(
        {"worker_presence_observed": False}, planner_enabled=True,
    ) == "worker_presence_unavailable"
    assert executive_dispatch_block_reason(
        {"worker_presence_observed": True}, planner_enabled=True,
    ) is None



@pytest.fixture
def postgres_executive_store():
    database_url = os.getenv("GEOLINK_TEST_POSTGRES_URL", "").strip()
    if not database_url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_exec_test_" + uuid.uuid4().hex[:12]
    admin_engine = create_engine(database_url, future=True)
    with admin_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    parsed = make_url(database_url)
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query)
    engine = create_engine(
        scoped_url.render_as_string(hide_password=False),
        pool_pre_ping=True,
        future=True,
    )
    try:
        yield ExecutiveManagementStore(engine, initialize_schema=True)
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()


def test_executive_supervision_persists_cycles_and_deduplicates_proposals_in_postgres(
    postgres_executive_store,
):
    store = postgres_executive_store
    snapshot = complete_snapshot(failed_queue_tasks=1, generated_at=1735000000)

    first = supervise_snapshot(
        snapshot, cycle_id="postgres-supervision-cycle-001", store=store,
    )
    replay = supervise_snapshot(
        snapshot, cycle_id="postgres-supervision-cycle-001", store=store,
    )
    later_cycle = supervise_snapshot(
        snapshot, cycle_id="postgres-supervision-cycle-002", store=store,
    )

    persisted_cycle = store.get_cycle("postgres-supervision-cycle-001")
    assert persisted_cycle is not None
    assert persisted_cycle["cycle"]["directive"].startswith("Recurring executive supervision:")
    assert persisted_cycle["cycle"]["generated_at"] == "1735000000"
    assert len(persisted_cycle["cycle"]["work_items"]) == 1
    assert replay["cycle"] == first["cycle"]
    assert later_cycle["status"] == "recorded"
    assert first["finding_count"] >= 1
    assert first["gap_count"] == 1
    assert first["work_item_count"] == 1
    assert first["activation_performed"] is False

    proposals = store.list_workforce_proposals(limit=10)
    assert len(proposals) == 1
    assert proposals[0]["proposal"]["status"] == "proposed"
    assert proposals[0]["proposal"]["requires_human_approval"] is True
    assert proposals[0]["proposal"]["activation_performed"] is False
    assert later_cycle["workforce_proposals"][0]["existing"] is True


def test_executive_cycle_dispatches_to_postgres_worker_and_completes_goal(monkeypatch):
    """Prove the persisted executive plan reaches a trusted worker and durable completion."""
    from cloud_planner_service import build_goal_steps, build_runtime
    from planning_service import PlanningService
    from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry

    database_url = os.getenv("GEOLINK_TEST_POSTGRES_URL", "").strip()
    if not database_url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    parsed = make_url(database_url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    schema = "geolink_exec_dispatch_" + uuid.uuid4().hex[:12]
    admin_engine = create_engine(parsed, future=True)
    with admin_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query).render_as_string(hide_password=False)
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "none")

    store_engine = create_engine(scoped_url, pool_pre_ping=True, future=True)
    queue = planner = None
    try:
        from postgres_task_queue import PostgreSQLTaskQueue
        schema_queue = PostgreSQLTaskQueue(scoped_url, initialize=True)
        schema_queue.close()
        store = ExecutiveManagementStore(store_engine, initialize_schema=True)
        cycle_id = "postgres-executive-dispatch-cycle"
        supervised = supervise_snapshot(
            complete_snapshot(failed_queue_tasks=1, generated_at=1735000100),
            cycle_id=cycle_id,
            store=store,
        )
        assert supervised["work_item_count"] == 1
        persisted = store.get_cycle(cycle_id)
        assert persisted is not None
        cycle_payload = persisted["cycle"]
        assert cycle_payload["work_items"]

        dispatch = dispatch_cycle_work_items(
            cycle_id, cycle_payload, database_url=scoped_url,
        )
        assert dispatch["submitted"] is True
        assert dispatch["execution_mode"] == "durable_queue_only"
        assert dispatch["provider_calls_performed"] is False
        assert dispatch["worker_processes_started"] is False

        queue, planner = build_runtime(scoped_url)
        goal = planner.get_goal(dispatch["goal_id"])
        assert goal["status"] == "queued"
        # Public goal snapshots intentionally expose lifecycle state, not internal
        # routing metadata. Resolve the trusted route from the persisted plan itself.
        _, persisted_plan, _ = planner._active(dispatch["goal_id"])
        planned_step = persisted_plan.steps[0]
        worker_id = planned_step.worker_id
        task_type = planned_step.task_type
        handler_results = []
        registry = WorkerRegistry()

        def trusted_handler(payload, context):
            context.ensure_lease()
            result = {
                "status": "verified",
                "goal_id": dispatch["goal_id"],
                "task_id": payload["task_request"]["task_id"],
                "worker_id": context.definition.worker_id,
            }
            handler_results.append(result)
            return result

        registry.register(
            WorkerDefinition(
                worker_id, "Approved integration-test specialist", "general",
                (task_type,), capabilities=("postgres-e2e",), model_provider="mock",
            ),
            trusted_handler,
        )
        execution = WorkerDispatcher(queue, registry).dispatch_once(
            worker_id, lease_seconds=30,
        )
        assert execution["status"] == "completed"
        assert len(handler_results) == 1
        assert handler_results[0]["status"] == "verified"

        planning = PlanningService(planner, build_goal_steps, interval_seconds=1)
        advanced = planning.run_forever(max_cycles=1)
        assert advanced["errors"] == 0
        completed = planner.get_goal(dispatch["goal_id"])
        assert completed["status"] == "completed"
        assert completed["steps"][0]["status"] == "completed"
    finally:
        if planner is not None:
            planner.close()
        if queue is not None:
            queue.close()
        store_engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()



def test_observed_worker_skill_gaps_become_executive_benchmark_work_and_review_proposals():
    store = FakeStore()
    report = {
        "agent_id": "coding_worker",
        "observed_execution_samples": 8,
        "observed_execution_successes": 3,
        "observed_execution_failures": 5,
        "observed_execution_success_rate": 3 / 8,
        "observed_execution_unverified_samples": 8,
        "verified_samples": 0,
    }

    result = supervise_snapshot(
        complete_snapshot(),
        cycle_id="skill-gap-cycle-001",
        store=store,
        evaluation_reports=[report],
    )

    assert result["skill_gap_recommendation_count"] == 1
    assert result["gap_count"] == 1
    assert result["skill_gap_analysis"]["automatic_training_performed"] is False
    assert result["skill_gap_analysis"]["automatic_skill_promotion_performed"] is False
    assert result["activation_performed"] is False
    work_item = store.cycles["skill-gap-cycle-001"]["work_items"][0]
    assert work_item["director"] == "evaluation_director"
    assert work_item["specialist"] == "testing_worker"
    assert "controlled" in work_item["objective"]
    proposal = next(iter(store.proposals.values()))
    assert proposal["requires_human_approval"] is True
    assert proposal["activation_performed"] is False
    assert "worker:coding_worker" in proposal["evidence"]
    assert "signal:unverified_operational_telemetry" in proposal["evidence"]


def test_skill_gap_integration_ignores_small_samples_and_healthy_workers():
    store = FakeStore()
    reports = [
        {
            "agent_id": "coding_worker",
            "observed_execution_samples": 4,
            "observed_execution_successes": 0,
            "observed_execution_failures": 4,
            "observed_execution_success_rate": 0.0,
        },
        {
            "agent_id": "testing_worker",
            "observed_execution_samples": 8,
            "observed_execution_successes": 8,
            "observed_execution_failures": 0,
            "observed_execution_success_rate": 1.0,
        },
    ]

    result = supervise_snapshot(
        complete_snapshot(),
        cycle_id="skill-gap-cycle-002",
        store=store,
        evaluation_reports=reports,
    )

    assert result["skill_gap_recommendation_count"] == 0
    assert result["gap_count"] == 0
    assert result["work_item_count"] == 0
    assert store.proposals == {}



def test_skill_gap_telemetry_reader_returns_bounded_aggregate_reports():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE geolink_agent_evaluation_evidence (
                    agent_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    passed BOOLEAN
                )
            """))
            connection.execute(text("""
                INSERT INTO geolink_agent_evaluation_evidence (agent_id, source, passed)
                VALUES
                    ('coding_worker', 'production_task', TRUE),
                    ('coding_worker', 'mock_simulation', FALSE),
                    ('coding_worker', 'untrusted_source', FALSE),
                    ('testing_worker', 'production_task', TRUE)
            """))
        result = load_skill_gap_evaluation_reports(engine)
        assert result["status"] == "available"
        assert result["error_type"] is None
        assert result["reports"] == [
            {
                "agent_id": "coding_worker",
                "observed_execution_samples": 2,
                "observed_execution_successes": 1,
                "observed_execution_failures": 1,
                "observed_execution_success_rate": 0.5,
                "observed_execution_unverified_samples": 2,
                "verified_samples": 0,
            },
            {
                "agent_id": "testing_worker",
                "observed_execution_samples": 1,
                "observed_execution_successes": 1,
                "observed_execution_failures": 0,
                "observed_execution_success_rate": 1.0,
                "observed_execution_unverified_samples": 1,
                "verified_samples": 0,
            },
        ]
    finally:
        engine.dispose()


def test_skill_gap_telemetry_reader_degrades_safely_when_evidence_table_is_missing():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        result = load_skill_gap_evaluation_reports(engine)
        assert result == {
            "status": "unavailable",
            "reports": [],
            "error_type": "OperationalError",
        }
    finally:
        engine.dispose()



def test_executive_portfolio_prioritizes_critical_gaps_before_bounded_capacity():
    kernel = ExecutiveManagementKernel(
        InstitutionalPolicy(max_parallel_work_items=2),
    )
    low = CapabilityGap(
        gap_id="low-storage-gap", domain="storage",
        symptom="Routine storage cleanup", evidence=("telemetry:low",), impact="low",
    )
    critical = CapabilityGap(
        gap_id="critical-runtime-gap", domain="runtime",
        symptom="Queue recovery is failing", evidence=("telemetry:critical",), impact="critical",
    )
    high = CapabilityGap(
        gap_id="high-security-gap", domain="security",
        symptom="Approval boundary needs review", evidence=("telemetry:high",), impact="high",
    )

    first = kernel.plan_cycle("Restore safe execution", [low, critical, high])
    replay = kernel.plan_cycle("Restore safe execution", [low, critical, high])

    assert [item.work_id for item in first.work_items] == [
        "gap-critical-runtime-gap", "gap-high-security-gap",
    ]
    assert [item.work_id for item in replay.work_items] == [
        item.work_id for item in first.work_items
    ]
    assert len(first.escalations) == 4


def test_executive_dispatch_preserves_dependencies_in_topological_order():
    class Queue:
        def close(self):
            pass

    class Planner:
        def __init__(self):
            self.payload = None
        def create_goal(self, goal_id, encoded, team_id, builder):
            import json
            self.payload = json.loads(encoded)
            return {"status": "created"}
        def close(self):
            pass

    planner = Planner()
    result = dispatch_cycle_work_items(
        "dependency-cycle",
        {
            "directive": "Repair then verify",
            "work_items": [
                {
                    "work_id": "verify",
                    "depends_on": ["repair"],
                    "objective": "Verify the repair",
                    "acceptance_criteria": ["independent regression passes"],
                },
                {
                    "work_id": "repair",
                    "depends_on": [],
                    "objective": "Repair the failed queue path",
                    "acceptance_criteria": ["root cause fixed"],
                },
            ],
        },
        database_url="postgresql+psycopg://user:pass@localhost/geolink",
        runtime_factory=lambda _url: (Queue(), planner),
    )

    assert result["submitted"] is True
    assert [step["objective"].split(" Acceptance criteria:")[0] for step in planner.payload["steps"]] == [
        "Repair the failed queue path", "Verify the repair",
    ]
    assert planner.payload["steps"][0]["depends_on"] == []
    assert planner.payload["steps"][1]["depends_on"] == ["work_01"]


def test_executive_dispatch_rejects_dependency_cycles_before_opening_runtime():
    def fail_factory(_url):
        raise AssertionError("invalid dependency graph must be rejected before runtime creation")

    with pytest.raises(ValueError, match="dependency graph contains a cycle"):
        dispatch_cycle_work_items(
            "cycle-invalid",
            {
                "directive": "Do not dispatch cyclic work",
                "work_items": [
                    {
                        "work_id": "first",
                        "depends_on": ["second"],
                        "objective": "First",
                        "acceptance_criteria": [],
                    },
                    {
                        "work_id": "second",
                        "depends_on": ["first"],
                        "objective": "Second",
                        "acceptance_criteria": [],
                    },
                ],
            },
            database_url="postgresql+psycopg://user:pass@localhost/geolink",
            runtime_factory=fail_factory,
        )


def test_postgres_executive_dispatch_receipt_is_durable_idempotent_and_immutable(postgres_executive_store):
    store = postgres_executive_store
    cycle_id = "dispatch-receipt-cycle-001"
    store.record_cycle(cycle_id, {"directive": "verify durable dispatch receipt"})
    receipt = {
        "goal_id": "geolink-institution-exec-0123456789abcdef",
        "source_cycle_id": cycle_id,
        "step_count": 2,
        "execution_mode": "durable_queue_only",
        "submitted": True,
        "provider_calls_performed": False,
        "worker_processes_started": False,
    }

    first = store.record_dispatch(cycle_id, receipt)
    replay = store.record_dispatch(cycle_id, receipt)
    persisted = store.get_dispatch(cycle_id)

    assert first == replay
    assert first["stored"] is True
    assert persisted is not None
    assert persisted["dispatch"] == receipt
    with pytest.raises(ValueError, match="different content"):
        store.record_dispatch(cycle_id, {**receipt, "step_count": 3})
