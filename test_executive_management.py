import pytest

from executive_management import (
    CapabilityGap, ExecutiveManagementKernel, InstitutionalPolicy,
)


def gap(**overrides):
    values = {
        "gap_id": "storage-gap-01",
        "domain": "storage",
        "symptom": "The memory backend cannot retain durable knowledge.",
        "evidence": ("PostgreSQL connection failure in integration run", "memory writes unavailable"),
        "impact": "high",
        "blocked_work": ("research-memory",),
    }
    values.update(overrides)
    return CapabilityGap(**values)


def test_organization_exposes_clear_reporting_lines():
    chart = ExecutiveManagementKernel.organization()
    roles = {item["role"]: item["reports_to"] for item in chart}
    assert roles["chief_executive"] is None
    assert roles["chief_of_staff"] == "chief_executive"
    assert roles["operations_director"] == "chief_of_staff"
    assert roles["specialist_worker"] == "relevant_director"


def test_gap_creates_a_reviewable_new_specialist_proposal_not_an_active_worker():
    proposal = ExecutiveManagementKernel().propose_workforce(gap())
    assert proposal.role == "storage_specialist"
    assert proposal.requires_human_approval is True
    assert proposal.status == "proposed"
    assert proposal.acceptance_tests
    assert "Activation requires human approval" in proposal.mission


def test_cycle_routes_storage_gap_and_escalates_infrastructure_boundary():
    cycle = ExecutiveManagementKernel().plan_cycle(
        "Restore durable institutional memory.", [gap()]
    )
    assert cycle.work_items[0].director == "operations_director"
    assert cycle.work_items[0].specialist == "operations_worker"
    assert any("protected infrastructure boundary" in item for item in cycle.escalations)
    assert any("executive review required" in item for item in cycle.escalations)


def test_unknown_domain_routes_to_chief_of_staff_without_inventing_specialist():
    cycle = ExecutiveManagementKernel().plan_cycle("Investigate.", [gap(domain="unknown")])
    assert cycle.work_items[0].director == "chief_of_staff"
    assert cycle.work_items[0].specialist == "coordination_worker"


def test_worker_promotion_fails_closed_until_all_reviews_and_approval_exist():
    kernel = ExecutiveManagementKernel()
    blocked = kernel.promotion_decision(
        proposal_id="staff-storage-01", evaluation_passed=True,
        security_review_passed=True, license_verified=True,
    )
    assert blocked["decision"] == "blocked"
    assert "authenticated_human_approval_required" in blocked["blockers"]
    assert blocked["activation_performed"] is False


def test_worker_promotion_is_only_eligible_after_gates_not_automatically_activated():
    decision = ExecutiveManagementKernel().promotion_decision(
        proposal_id="staff-storage-01", evaluation_passed=True,
        security_review_passed=True, license_verified=True,
        authenticated_approver="operator:verified",
    )
    assert decision["decision"] == "eligible_for_review"
    assert decision["activation_performed"] is False


def test_failed_evaluation_blocks_worker_promotion():
    decision = ExecutiveManagementKernel().promotion_decision(
        proposal_id="staff-research-01", evaluation_passed=False,
        security_review_passed=True, license_verified=True,
        authenticated_approver="operator:verified",
    )
    assert decision["decision"] == "blocked"
    assert "evaluation_passed" in decision["blockers"]


def test_policy_rejects_unbounded_execution_limits():
    with pytest.raises(ValueError):
        InstitutionalPolicy(max_parallel_work_items=1000)


def test_gap_requires_evidence_and_valid_impact():
    with pytest.raises(ValueError):
        CapabilityGap("storage-gap-02", "storage", "No evidence", ())
    with pytest.raises(ValueError):
        gap(impact="catastrophic")
