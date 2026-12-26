import pytest

from agent_capability_framework import (
    SkillRegistry, diagnose_runtime, evaluate_technology_candidate, route_specialist,
)


def test_skill_registry_exposes_distinct_reusable_specialist_capabilities():
    registry = SkillRegistry()
    skills = registry.list_skills()
    assert len(skills) >= 10
    assert len({item["task_type"] for item in skills}) == len(skills)
    assert all(item["required_evidence"] and item["guardrails"] for item in skills)


@pytest.mark.parametrize(("objective", "skill_id"), [
    ("Research current MCP standards and official docs", "research"),
    ("Implement a retry bug fix", "coding"),
    ("Review security and SSRF risks", "security"),
    ("Run regression tests and verify", "testing"),
    ("Diagnose worker failure and recovery", "operations"),
    ("Coordinate parallel agents and replan", "coordination"),
    ("Evaluate an emerging technology hypothesis", "innovation"),
])
def test_specialist_routing_is_deterministic_and_role_specific(objective, skill_id):
    assert route_specialist(objective).skill_id == skill_id


def test_runtime_diagnostics_produce_bounded_recovery_actions():
    findings = diagnose_runtime({
        "failed_workflows": 1, "idle_worker_cycles": 4,
        "expired_leases": 2, "blocked_tasks": 1, "failed_queue_tasks": 0,
    })
    assert {item["code"] for item in findings} == {
        "workflow.failures", "workers.idle", "queue.expired_leases", "planning.blocked",
    }
    assert all(item["action"] for item in findings)


def test_missing_telemetry_is_not_misreported_as_healthy():
    finding = diagnose_runtime({})[0]
    assert finding["code"] == "runtime.telemetry_gaps"
    assert "before declaring the platform healthy" in finding["action"]


def test_complete_clean_telemetry_can_report_no_observed_incident():
    finding = diagnose_runtime({
        "failed_workflows": 0, "idle_worker_cycles": 0,
        "expired_leases": 0, "blocked_tasks": 0, "failed_queue_tasks": 0,
    })[0]
    assert finding["code"] == "runtime.no_observed_incident"


def test_technology_candidate_requires_sources_and_security_and_reproducible_evidence():
    decision = evaluate_technology_candidate({
        "name": "Candidate protocol", "source_urls": ["https://example.org/spec"],
        "maturity": "stable", "license": "open",
        "security_reviewed": True, "reproducible_test": True,
    })
    assert decision["decision"] == "eligible_for_human_review"
    assert decision["auto_install"] is False
    assert decision["auto_enable"] is False


def test_experimental_or_unreviewed_technology_remains_research_only():
    decision = evaluate_technology_candidate({
        "name": "Unproven framework", "source_urls": ["https://example.org"],
        "maturity": "experimental", "license": "unknown",
        "security_reviewed": False, "reproducible_test": False,
    })
    assert decision["decision"] == "research_only"
    assert set(decision["blockers"]) == {
        "experimental_maturity", "license_unverified",
        "security_review_required", "reproducible_test_required",
    }


def test_candidate_rejects_non_https_or_missing_provenance():
    with pytest.raises(ValueError):
        evaluate_technology_candidate({
            "name": "bad", "source_urls": ["http://example.org"],
            "maturity": "stable", "license": "open",
            "security_reviewed": True, "reproducible_test": True,
        })


def test_failed_queue_tasks_create_recovery_findings():
    finding = next(item for item in diagnose_runtime({
        "failed_queue_tasks": 2, "failed_workflows": 0,
        "idle_worker_cycles": 0, "expired_leases": 0, "blocked_tasks": 0,
    }) if item["code"] == "queue.failed_tasks")
    assert finding["severity"] == "high"
    assert "attempt history" in finding["action"]


def test_model_intelligence_objectives_route_to_dedicated_specialist():
    skill = route_specialist("Study model architectures, MoE, distillation and reproduce capabilities")
    assert skill.skill_id == "model_intelligence"
    assert skill.task_type == "ai.task.model_intelligence"

def test_missing_queue_and_workflow_telemetry_are_not_reported_as_healthy():
    findings = diagnose_runtime({
        "queue_telemetry_error": "OperationalError",
        "workflow_telemetry_error": "HTTPError",
    })
    codes = {finding["code"] for finding in findings}
    assert "queue.telemetry_unavailable" in codes
    assert "workflow.telemetry_unavailable" in codes
    assert all(
        finding["severity"] == "high"
        for finding in findings
        if finding["code"].endswith("telemetry_unavailable")
    )


def test_diagnose_runtime_flags_expired_worker_presence_leases():
    from agent_capability_framework import diagnose_runtime

    findings = diagnose_runtime({
        "failed_workflows": 0,
        "idle_worker_cycles": 0,
        "expired_leases": 0,
        "blocked_tasks": 0,
        "failed_queue_tasks": 0,
        "worker_instances_observed": 3,
        "workers_online": 1,
        "expired_worker_leases": 2,
    })
    assert any(item["code"] == "workers.stale" for item in findings)


def test_diagnose_runtime_does_not_treat_missing_worker_telemetry_as_healthy():
    from agent_capability_framework import diagnose_runtime

    findings = diagnose_runtime({
        "failed_workflows": 0,
        "idle_worker_cycles": 0,
        "expired_leases": 0,
        "blocked_tasks": 0,
        "failed_queue_tasks": 0,
        "workers_telemetry_error": "schema_unavailable",
    })
    assert any(item["code"] == "workers.telemetry_unavailable" for item in findings)
    assert any(item["code"] == "runtime.telemetry_gaps" for item in findings)


def test_diagnose_runtime_escalates_queued_work_when_no_worker_is_online():
    from agent_capability_framework import diagnose_runtime

    findings = diagnose_runtime({
        "failed_workflows": 0,
        "idle_worker_cycles": 0,
        "expired_leases": 0,
        "blocked_tasks": 0,
        "failed_queue_tasks": 0,
        "queued_tasks": 3,
        "ready_approved_openrouter_tasks": 3,
        "worker_presence_observed": True,
        "worker_instances_observed": 0,
        "workers_online": 0,
        "expired_worker_leases": 0,
    })
    finding = next(item for item in findings if item["code"] == "workers.idle")
    assert finding["severity"] == "high"
    assert "Approved OpenRouter tasks are ready" in finding["cause"]


def test_diagnose_runtime_escalates_explicitly_unobserved_worker_presence():
    from agent_capability_framework import diagnose_runtime

    findings = diagnose_runtime({
        "failed_workflows": 0,
        "idle_worker_cycles": 0,
        "expired_leases": 0,
        "blocked_tasks": 0,
        "failed_queue_tasks": 0,
        "worker_presence_observed": False,
    })
    assert any(item["code"] == "workers.telemetry_unavailable" for item in findings)
    assert any(item["code"] == "runtime.telemetry_gaps" for item in findings)


def test_diagnose_runtime_does_not_flag_intentionally_idle_scheduled_workers():
    from agent_capability_framework import diagnose_runtime

    findings = diagnose_runtime({
        "failed_workflows": 0,
        "idle_worker_cycles": 0,
        "expired_leases": 0,
        "blocked_tasks": 0,
        "failed_queue_tasks": 0,
        "queued_tasks": 0,
        "worker_presence_observed": True,
        "worker_instances_observed": 1,
        "workers_online": 0,
        "expired_worker_leases": 0,
    })
    assert not any(item["code"] in {"workers.offline", "workers.idle", "workers.stale"} for item in findings)
