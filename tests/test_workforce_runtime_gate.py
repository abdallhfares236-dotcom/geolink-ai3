from datetime import datetime, timedelta, timezone

import pytest

from worker_runtime import WorkerDefinition, WorkerRegistry
from workforce_runtime_gate import WorkforceRuntimeGate, WorkforceReadinessError


NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)


def good_records():
    return {
        "evaluation": {
            "agent_id": "research_worker",
            "verified_samples": 12,
            "wilson_lower_bound_95": 0.72,
            "verified_test_records": 2,
            "failed_test_records": 0,
        },
        "presence": {
            "worker_id": "research_worker",
            "status": "online",
            "lease_expires_at": NOW.timestamp() + 300,
        },
        "lifecycle": {"status": "staging_approved", "chain_valid": True},
    }


def build_gate(*, approval=True, records=None):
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
    source = records or good_records()
    calls = []

    def verify(task_id, worker_id, task_type):
        calls.append((task_id, worker_id, task_type))
        return approval

    gate = WorkforceRuntimeGate(
        registry,
        lambda worker_id: source["evaluation"],
        lambda worker_id: source["presence"],
        lambda worker_id: source["lifecycle"],
        verify,
    )
    return gate, calls


def test_exact_task_with_all_independent_gates_is_ready_without_dispatch():
    gate, calls = build_gate()
    result = gate.assess(
        worker_id="research_worker",
        task_id="task-2027-001",
        task_type="ai.task.research",
        now=NOW,
    )

    assert result["status"] == "ready"
    assert result["blockers"] == []
    assert calls == [("task-2027-001", "research_worker", "ai.task.research")]
    assert result["dispatch_performed"] is False
    assert result["worker_activated"] is False
    assert result["provider_calls_performed"] is False


@pytest.mark.parametrize(
    ("record_name", "record", "expected"),
    [
        ("lifecycle", {"status": "proposed", "chain_valid": True},
         "workforce_lifecycle_not_staging_approved"),
        ("lifecycle", {"status": "staging_approved", "chain_valid": False},
         "workforce_lifecycle_chain_unverified"),
        ("evaluation", {"agent_id": "research_worker", "verified_samples": 2,
                        "wilson_lower_bound_95": 0.9, "verified_test_records": 1,
                        "failed_test_records": 0},
         "insufficient_verified_non_mock_evidence"),
        ("evaluation", {"agent_id": "research_worker", "verified_samples": 12,
                        "wilson_lower_bound_95": 0.4, "verified_test_records": 1,
                        "failed_test_records": 0},
         "verified_reliability_below_threshold"),
        ("evaluation", {"agent_id": "research_worker", "verified_samples": 12,
                        "wilson_lower_bound_95": 10**400, "verified_test_records": 1,
                        "failed_test_records": 0},
         "verified_reliability_below_threshold"),
        ("evaluation", {"agent_id": "research_worker", "verified_samples": 12,
                        "wilson_lower_bound_95": 0.9, "verified_test_records": 0,
                        "failed_test_records": 0},
         "verified_test_evidence_missing"),
        ("evaluation", {"agent_id": "research_worker", "verified_samples": 12,
                        "wilson_lower_bound_95": 0.9, "verified_test_records": 1,
                        "failed_test_records": 1},
         "verified_test_failure_present"),
        ("presence", {"worker_id": "research_worker", "status": "offline",
                      "lease_expires_at": NOW.timestamp() + 300},
         "worker_not_online"),
        ("presence", {"worker_id": "research_worker", "status": "online",
                      "lease_expires_at": NOW.timestamp() - 1},
         "worker_presence_lease_expired"),
        ("presence", {"worker_id": "other_worker", "status": "online",
                      "lease_expires_at": NOW.timestamp() + 300},
         "worker_presence_identity_mismatch"),
    ],
)
def test_independent_workforce_gates_fail_closed(record_name, record, expected):
    records = good_records()
    records[record_name] = record
    gate, calls = build_gate(records=records)
    result = gate.assess(
        worker_id="research_worker",
        task_id="task-2027-002",
        task_type="ai.task.research",
        now=NOW,
    )

    assert result["status"] == "blocked"
    assert expected in result["blockers"]
    assert result["dispatch_performed"] is False
    assert calls == []


def test_task_scoped_approval_is_required():
    gate, calls = build_gate(approval=False)
    result = gate.assess(
        worker_id="research_worker",
        task_id="task-2027-003",
        task_type="ai.task.research",
        now=NOW,
    )

    assert result["status"] == "blocked"
    assert "exact_task_scoped_approval_missing_or_invalid" in result["blockers"]
    assert calls == [("task-2027-003", "research_worker", "ai.task.research")]


def test_approval_verifier_exception_fails_closed():
    gate, _ = build_gate()

    def unavailable(task_id, worker_id, task_type):
        raise RuntimeError("approval store unavailable")

    gate.approval_verifier = unavailable
    result = gate.assess(
        worker_id="research_worker",
        task_id="task-2027-004",
        task_type="ai.task.research",
        now=NOW,
    )

    assert result["status"] == "blocked"
    assert "exact_task_scoped_approval_missing_or_invalid" in result["blockers"]


def test_wrong_worker_route_is_blocked_before_store_lookups():
    gate, calls = build_gate()
    result = gate.assess(
        worker_id="other_worker",
        task_id="task-2027-005",
        task_type="ai.task.research",
        now=NOW,
    )

    assert result["status"] == "blocked"
    assert "task_type_routes_to_different_worker" in result["blockers"]
    assert calls == []


def test_malformed_time_and_naive_now_fail_closed():
    records = good_records()
    records["presence"]["lease_expires_at"] = "2027-01-01T12:05:00"
    gate, calls = build_gate(records=records)
    result = gate.assess(
        worker_id="research_worker",
        task_id="task-2027-006",
        task_type="ai.task.research",
        now=NOW,
    )
    assert "worker_presence_lease_invalid" in result["blockers"]
    assert calls == []

    with pytest.raises(WorkforceReadinessError):
        gate.assess(
            worker_id="research_worker",
            task_id="task-2027-007",
            task_type="ai.task.research",
            now=datetime(2027, 1, 1, 12, 0),
        )


def test_store_reader_failures_are_blocked():
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition("research_worker", "Research worker", "researcher",
                         ("ai.task.research",)),
        lambda payload, context: {"ok": True},
    )
    gate = WorkforceRuntimeGate(
        registry,
        lambda worker_id: (_ for _ in ()).throw(RuntimeError("ledger unavailable")),
        lambda worker_id: good_records()["presence"],
        lambda worker_id: good_records()["lifecycle"],
        lambda *_: True,
    )
    result = gate.assess(
        worker_id="research_worker",
        task_id="task-2027-008",
        task_type="ai.task.research",
        now=NOW,
    )
    assert result["status"] == "blocked"
    assert "evaluation_ledger_unavailable" in result["blockers"]
    assert "exact_task_scoped_approval_missing_or_invalid" in result["blockers"]


def test_invalid_policy_bounds_are_rejected():
    registry = WorkerRegistry()
    callbacks = (lambda *_: {}, lambda *_: {}, lambda *_: {}, lambda *_: True)
    with pytest.raises(ValueError):
        WorkforceRuntimeGate(registry, *callbacks, minimum_verified_samples=0)
    with pytest.raises(ValueError):
        WorkforceRuntimeGate(registry, *callbacks, minimum_wilson_lower_bound=float("nan"))


def test_empty_authoritative_records_fail_closed():
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition("research_worker", "Research worker", "researcher",
                         ("ai.task.research",)),
        lambda payload, context: {"ok": True},
    )
    gate = WorkforceRuntimeGate(
        registry,
        lambda worker_id: {},
        lambda worker_id: {},
        lambda worker_id: {},
        lambda *_: True,
    )
    result = gate.assess(
        worker_id="research_worker",
        task_id="task-2027-009",
        task_type="ai.task.research",
        now=NOW,
    )
    assert result["status"] == "blocked"
    assert "evaluation_evidence_unavailable" in result["blockers"]
    assert "worker_presence_unavailable" in result["blockers"]
    assert "workforce_lifecycle_unavailable" in result["blockers"]



def test_lifecycle_lookup_uses_exact_proposal_id_when_supplied():
    gate, _ = build_gate()
    observed = []
    original = gate.lifecycle_loader

    def load(proposal_id):
        observed.append(proposal_id)
        return original("research_worker")

    gate.lifecycle_loader = load
    result = gate.assess(
        worker_id="research_worker",
        task_id="task-2027-010",
        task_type="ai.task.research",
        proposal_id="staff-research-gap",
        now=NOW,
    )
    assert result["status"] == "ready"
    assert result["proposal_id"] == "staff-research-gap"
    assert observed == ["staff-research-gap"]
