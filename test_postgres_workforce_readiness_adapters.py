from datetime import datetime, timezone

from sqlalchemy import create_engine

from worker_runtime import WorkerDefinition, WorkerRegistry
from workforce_lifecycle import WorkforceLifecycleStore
from postgres_workforce_readiness import PostgreSQLWorkforceReadinessAdapters


class Result:
    def __init__(self, row):
        self.row = row

    def mappings(self):
        return self

    def first(self):
        return self.row

    def all(self):
        return [self.row] if self.row is not None else []


class Connection:
    def __init__(self, rows):
        self.rows = rows
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append((sql, params or {}))
        if "geolink_worker_presence" in sql:
            return Result(self.rows.get("presence"))
        if "geolink_provider_approvals" in sql:
            return Result(self.rows.get("approval"))
        raise AssertionError("unexpected query")


def make_adapters(monkeypatch, rows):
    engine = create_engine("sqlite://")
    monkeypatch.setattr(engine.dialect, "name", "postgresql")
    connection = Connection(rows)
    monkeypatch.setattr(engine, "connect", lambda: connection)
    lifecycle = WorkforceLifecycleStore(engine)
    monkeypatch.setattr(
        lifecycle, "verify_chain",
        lambda proposal_id: {
            "valid": True, "complete": True,
            "status": "staging_approved",
            "verified_events": 2, "total_events": 2,
        },
    )
    adapters = PostgreSQLWorkforceReadinessAdapters(
        engine, lifecycle,
        lambda worker_id: {
            "agent_id": worker_id, "verified_samples": 12,
            "wilson_lower_bound_95": 0.72,
            "verified_test_records": 2, "failed_test_records": 0,
        },
    )
    return adapters, connection


def approved_row(**overrides):
    row = {
        "task_type": "ai.task.research",
        "task_status": "queued",
        "lease_owner": None,
        "lease_until": None,
        "status": "approved",
        "allowed_providers_json": '["openrouter"]',
        "allowed_models_json": '["model-a:free"]',
        "allow_paid_calls": False,
        "allow_free_calls": True,
        "expires_at": 3000.0,
        "now_epoch": 2000.0,
        "task_model": "model-a:free",
    }
    row.update(overrides)
    return row


def test_adapters_read_presence_and_verify_exact_task_approval(monkeypatch):
    adapters, connection = make_adapters(monkeypatch, {
        "presence": {
            "worker_id": "research_worker",
            "status": "online",
            "lease_expires_at": 3000.0,
        },
        "approval": approved_row(),
    })

    assert adapters.worker_presence("research_worker")["status"] == "online"
    assert adapters.exact_task_approval(
        "task-001", "research_worker", "ai.task.research"
    ) is True
    assert "a.task_id=:task_id" in connection.statements[-1][0]
    assert "task_request,task_id" in connection.statements[-1][0]
    assert "task_request,model_name" in connection.statements[-1][0]
    assert "j.task_type" in connection.statements[-1][0]


def test_approval_adapter_fails_closed_for_route_and_policy_mismatch(monkeypatch):
    for overrides in (
        {"task_type": "ai.task.other"},
        {"task_status": "completed"},
        {"task_status": "running", "lease_owner": None, "lease_until": 2500.0},
        {"task_status": "running", "lease_owner": "worker-a", "lease_until": 1999.0},
        {"status": "revoked"},
        {"allow_paid_calls": True},
        {"allow_free_calls": False},
        {"expires_at": 1999.0},
        {"expires_at": float("inf")},
        {"expires_at": float("nan")},
        {"allowed_providers_json": '["other"]'},
        {"allowed_models_json": '["paid-model"]'},
        {"task_model": "unapproved-model:free"},
        {"allowed_models_json": "not-json"},
    ):
        adapters, _ = make_adapters(monkeypatch, {"approval": approved_row(**overrides)})
        assert adapters.exact_task_approval(
            "task-002", "research_worker", "ai.task.research"
        ) is False


def test_adapter_callbacks_keep_lifecycle_and_evaluation_sources_explicit(monkeypatch):
    adapters, _ = make_adapters(monkeypatch, {
        "presence": {
            "worker_id": "research_worker",
            "status": "online",
            "lease_expires_at": 3000.0,
        },
    })
    callbacks = adapters.gate_callbacks()
    assert len(callbacks) == 4
    assert callbacks[0]("research_worker")["verified_samples"] == 12
    assert callbacks[1]("research_worker")["worker_id"] == "research_worker"
    lifecycle = callbacks[2]("staff-research-gap")
    assert lifecycle["chain_valid"] is True
    assert lifecycle["status"] == "staging_approved"
    assert callbacks[3]("task-003", "research_worker", "ai.task.research") is False



def test_production_adapter_factory_composes_registry_and_all_evidence_gates(monkeypatch):
    from datetime import datetime, timezone

    now = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
    adapters, _ = make_adapters(monkeypatch, {
        "presence": {
            "worker_id": "free-model-worker-host",
            "status": "online",
            "lease_expires_at": now.timestamp() + 300,
            "task_types_json": '["ai.task.research"]',
        },
        "approval": approved_row(),
    })
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition(
            worker_id="research_worker",
            name="Research worker",
            role="researcher",
            task_types=("ai.task.research",),
        ),
        lambda payload, context: {"ok": True},
    )
    gate = adapters.create_gate(registry)
    result = gate.assess(
        worker_id="research_worker",
        task_id="task-004",
        task_type="ai.task.research",
        proposal_id="staff-research-gap",
        now=now,
    )
    assert result["status"] == "ready"
    assert result["dispatch_performed"] is False
    assert result["worker_activated"] is False


def test_approval_adapter_accepts_only_a_live_fenced_running_claim(monkeypatch):
    active, connection = make_adapters(monkeypatch, {
        "approval": approved_row(
            task_status="running",
            lease_owner="runtime-worker-1",
            lease_until=2500.0,
        ),
    })
    assert active.exact_task_approval(
        "task-claimed", "research_worker", "ai.task.research"
    ) is True
    assert "j.lease_owner" in connection.statements[-1][0]
    assert "j.lease_until" in connection.statements[-1][0]

    expired, _ = make_adapters(monkeypatch, {
        "approval": approved_row(
            task_status="running",
            lease_owner="runtime-worker-1",
            lease_until=1999.0,
        ),
    })
    assert expired.exact_task_approval(
        "task-expired", "research_worker", "ai.task.research"
    ) is False


def test_presence_adapter_binds_specialist_to_live_host_advertising_its_routes(monkeypatch):
    adapters, _ = make_adapters(monkeypatch, {
        "presence": {
            "worker_id": "runtime-host-7",
            "status": "online",
            "lease_expires_at": 3000.0,
            "task_types_json": '["ai.task.research", "ai.task.review"]',
        },
    })
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition(
            worker_id="research_worker",
            name="Research worker",
            role="researcher",
            task_types=("ai.task.research",),
        ),
        lambda payload, context: {"ok": True},
    )
    presence = adapters.worker_presence("research_worker", workers=registry)
    assert presence["worker_id"] == "research_worker"
    assert presence["instance_worker_id"] == "runtime-host-7"
    assert presence["status"] == "online"


def test_presence_adapter_rejects_host_that_does_not_advertise_specialist_route(monkeypatch):
    adapters, _ = make_adapters(monkeypatch, {
        "presence": {
            "worker_id": "runtime-host-8",
            "status": "online",
            "lease_expires_at": 3000.0,
            "task_types_json": '["ai.task.other"]',
        },
    })
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition(
            worker_id="research_worker",
            name="Research worker",
            role="researcher",
            task_types=("ai.task.research",),
        ),
        lambda payload, context: {"ok": True},
    )
    assert adapters.worker_presence("research_worker", workers=registry) is None
