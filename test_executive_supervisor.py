import pytest

from executive_management import ExecutiveManagementKernel
from executive_supervisor import gaps_from_diagnostics, supervise_snapshot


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
