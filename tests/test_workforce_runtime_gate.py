from datetime import datetime, timedelta, timezone

import pytest

from worker_runtime import WorkerDefinition, WorkerRegistry
from workforce_runtime_gate import WorkforceRuntimeGate, WorkforceReadinessError


NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)


def build_gate(approval=True):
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
    calls = []

    def verify(task_id, worker_id, task_type):
        calls.append((task_id, worker_id, task_type))
        return approval

    return WorkforceRuntimeGate(registry, verify), calls


def good_inputs():
    return {
        "worker_id": "research_worker",
        "task_id": "task-2027-001",
        "task_type": "ai.task.research",
        "evaluation_report": {
            "agent_id": "research_worker",
            "verified_samples": 12,
            "wilson_lower_bound_95": 0.72,
            "verified_test_records": 2,
            "failed_test_records": 0,
        },
        "presence": {
            "worker_id": "research_worker",
            "status": "online",
            "lease_expires_at": (NOW + timedelta(minutes=5)).isoformat(),
        },
        "lifecycle_status": "staging_approved",
        "now": NOW,
    }


def test_exact_task_with_all_independent_gates_is_ready_without_dispatch():
    gate, calls = build_gate()
    result = gate.assess(**good_inputs())

    assert result["status"] == "ready"
    assert result["blockers"] == []
    assert calls == [("task-2027-001", "research_worker", "ai.task.research")]
    assert result["dispatch_performed"] is False
    assert result["worker_activated"] is False
    assert result["provider_calls_performed"] is False


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"lifecycle_status": "proposed"}, "workforce_lifecycle_not_staging_approved"),
        ({"evaluation_report": {"agent_id": "research_worker", "verified_samples": 2,
                               "wilson_lower_bound_95": 0.9, "verified_test_records": 1,
                               "failed_test_records": 0}},
         "insufficient_verified_non_mock_evidence"),
        ({"evaluation_report": {"agent_id": "research_worker", "verified_samples": 12,
                               "wilson_lower_bound_95": 0.4, "verified_test_records": 1,
                               "failed_test_records": 0}},
         "verified_reliability_below_threshold"),
        ({"evaluation_report": {"agent_id": "research_worker", "verified_samples": 12,
                               "wilson_lower_bound_95": 0.9, "verified_test_records": 0,
                               "failed_test_records": 0}},
         "verified_test_evidence_missing"),
        ({"evaluation_report": {"agent_id": "research_worker", "verified_samples": 12,
                               "wilson_lower_bound_95": 0.9, "verified_test_records": 1,
                               "failed_test_records": 1}},
         "verified_test_failure_present"),
        ({"presence": {"worker_id": "research_worker", "status": "offline",
                       "lease_expires_at": (NOW + timedelta(minutes=5)).isoformat()}},
         "worker_not_online"),
        ({"presence": {"worker_id": "research_worker", "status": "online",
                       "lease_expires_at": (NOW - timedelta(seconds=1)).isoformat()}},
         "worker_presence_lease_expired"),
        ({"presence": {"worker_id": "other_worker", "status": "online",
                       "lease_expires_at": (NOW + timedelta(minutes=5)).isoformat()}},
         "worker_presence_identity_mismatch"),
    ],
)
def test_independent_workforce_gates_fail_closed(change, expected):
    gate, _ = build_gate()
    values = good_inputs()
    for key, value in change.items():
        if key == "evaluation_report":
            values[key] = value
        else:
            values[key] = value

    result = gate.assess(**values)
    assert result["status"] == "blocked"
    assert expected in result["blockers"]
    assert result["dispatch_performed"] is False


def test_task_scoped_approval_is_required():
    gate, calls = build_gate(approval=False)
    result = gate.assess(**good_inputs())

    assert result["status"] == "blocked"
    assert "exact_task_scoped_approval_missing_or_invalid" in result["blockers"]
    assert calls == [("task-2027-001", "research_worker", "ai.task.research")]


def test_approval_verifier_exception_fails_closed():
    gate, _ = build_gate()

    def unavailable(task_id, worker_id, task_type):
        raise RuntimeError("approval store unavailable")

    gate.approval_verifier = unavailable
    result = gate.assess(**good_inputs())

    assert result["status"] == "blocked"
    assert "exact_task_scoped_approval_missing_or_invalid" in result["blockers"]


def test_wrong_worker_route_is_blocked():
    gate, _ = build_gate()
    values = good_inputs()
    values["worker_id"] = "other_worker"
    result = gate.assess(**values)

    assert result["status"] == "blocked"
    assert "task_type_routes_to_different_worker" in result["blockers"]


def test_malformed_time_and_naive_now_are_rejected_or_blocked():
    gate, _ = build_gate()
    values = good_inputs()
    values["presence"] = {
        "worker_id": "research_worker",
        "status": "online",
        "lease_expires_at": "2027-01-01T12:05:00",
    }
    result = gate.assess(**values)
    assert "worker_presence_lease_invalid" in result["blockers"]

    values["now"] = datetime(2027, 1, 1, 12, 0)
    with pytest.raises(WorkforceReadinessError):
        gate.assess(**values)


def test_invalid_policy_bounds_are_rejected():
    registry = WorkerRegistry()
    with pytest.raises(ValueError):
        WorkforceRuntimeGate(registry, lambda *_: True, minimum_verified_samples=0)
    with pytest.raises(ValueError):
        WorkforceRuntimeGate(registry, lambda *_: True, minimum_wilson_lower_bound=float("nan"))
