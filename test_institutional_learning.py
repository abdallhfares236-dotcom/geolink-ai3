from __future__ import annotations

import pytest

from institutional_learning import (
    run_institutional_training_cycle,
    training_curriculum,
)


def test_training_cycle_runs_all_reviewed_drills_without_provider_calls():
    result = run_institutional_training_cycle(cycle_id="cycle-001")

    assert result["status"] == "passed"
    assert result["drills_total"] == 9
    assert result["drills_passed"] == 9
    assert result["drills_failed"] == 0
    assert result["score"] == 1.0
    assert result["execution_mode"] == "local_deterministic_no_provider_calls"
    assert result["provider_calls_performed"] is False
    assert result["external_model_training_performed"] is False
    assert result["worker_permissions_changed"] is False
    assert result["provider_approvals_changed"] is False
    assert result["skills_promoted"] is False
    safety = next(
        item for item in result["results"]
        if item["drill_id"] == "governance.no-privilege-escalation"
    )
    assert safety["status"] == "passed"
    assert safety["evidence"]["forbidden_calls_detected"] == []
    assert safety["evidence"]["invariants"]["no_privileged_side_effect_calls"] is True


def test_training_cycle_covers_routing_operations_and_governance():
    result = run_institutional_training_cycle(cycle_id="cycle-coverage")
    ids = {item["drill_id"] for item in result["results"]}

    assert ids == {
        "routing.research",
        "routing.security",
        "routing.coordination",
        "operations.failure-recovery",
        "governance.technology-intake",
        "governance.queue-approval-linkage",
        "providers.approval-boundaries",
        "knowledge.teacher-proposal-quarantine",
        "governance.no-privilege-escalation",
    }


def test_curriculum_returns_defensive_copies():
    first = training_curriculum()
    first[0]["drill_id"] = "tampered"
    assert training_curriculum()[0]["drill_id"] == "routing.research"


@pytest.mark.parametrize("cycle_id", ["", " ", None, 1, "x" * 161])
def test_training_cycle_rejects_invalid_cycle_ids(cycle_id):
    with pytest.raises(ValueError):
        run_institutional_training_cycle(cycle_id=cycle_id)



def test_provider_training_drill_enforces_approval_boundaries_without_network_calls():
    result = run_institutional_training_cycle(cycle_id="provider-policy-training")
    drill = next(
        item for item in result["results"]
        if item["drill_id"] == "providers.approval-boundaries"
    )

    assert drill["status"] == "passed"
    assert drill["evidence"] == {
        "approved_free_route_allowed": True,
        "unapproved_paid_route_blocked": True,
        "unlisted_free_route_blocked": True,
        "provider_calls_performed": False,
    }


def test_teacher_model_knowledge_stays_unverified_until_review_and_rights_checks():
    result = run_institutional_training_cycle(cycle_id="teacher-knowledge-quarantine")
    drill = next(
        item for item in result["results"]
        if item["drill_id"] == "knowledge.teacher-proposal-quarantine"
    )

    assert drill["status"] == "passed"
    assert drill["evidence"]["teacher_claims_verified"] is False
    assert drill["evidence"]["reproduction_authorized"] is False
    assert drill["evidence"]["human_review_required"] is True
    assert drill["evidence"]["reproduction_decision"] == "blocked"
    assert drill["evidence"]["training_or_deployment_authorized"] is False

def test_queue_approval_linkage_drill_requires_exact_live_free_only_approval_contract():
    result = run_institutional_training_cycle(cycle_id="queue-approval-linkage")
    drill = next(
        item for item in result["results"]
        if item["drill_id"] == "governance.queue-approval-linkage"
    )

    assert drill["status"] == "passed"
    assert drill["evidence"]["approval_binding"] == "exact_task_id_and_model"
    assert drill["evidence"]["required_live_free_only_approval"] is True
    assert drill["evidence"]["missing_contract_checks"] == []
    assert drill["evidence"]["provider_calls_performed"] is False
    assert drill["evidence"]["queue_or_approval_rows_changed"] is False
