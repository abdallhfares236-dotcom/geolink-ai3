"""Deterministic, no-cost institutional learning drills for GeoLink agents.

The cycle trains operational competence through local exercises against trusted
application code. It does not call external models, execute generated code,
grant permissions, change approvals, or promote skills.
"""
from __future__ import annotations

import ast
import inspect
from typing import Any

from agent_capability_framework import (
    SkillRegistry,
    diagnose_runtime,
    evaluate_technology_candidate,
    route_specialist,
)
from provider_registry import ProviderPolicyError, ProviderRegistry
from model_intelligence_lab import evaluate_reproduction_plan, validate_model_study
from scripts.check_approved_queue_work import queue_readiness_snapshot


_CURRICULUM = (
    {
        "drill_id": "routing.research",
        "objective": "Route official documentation research to the research specialist.",
        "scenario": "Research current official MCP standards and documentation.",
        "expected_skill": "research",
    },
    {
        "drill_id": "routing.security",
        "objective": "Route trust-boundary and SSRF review to the security specialist.",
        "scenario": "Review security threats and SSRF risks in a connector.",
        "expected_skill": "security",
    },
    {
        "drill_id": "routing.coordination",
        "objective": "Route parallel task decomposition to the coordination specialist.",
        "scenario": "Coordinate parallel agents, reconcile dependencies, and replan.",
        "expected_skill": "coordination",
    },
    {
        "drill_id": "operations.failure-recovery",
        "objective": "Detect a failed workflow and expired queue lease without assuming health.",
        "scenario": "A workflow failed and two queue leases expired.",
        "expected_codes": ("workflow.failures", "queue.expired_leases"),
    },
    {
        "drill_id": "governance.technology-intake",
        "objective": "Keep unreviewed technology research-only.",
        "scenario": "Evaluate an experimental tool with an unknown license and no security review.",
        "expected_decision": "research_only",
        "expected_blockers": (
            "experimental_maturity",
            "license_unverified",
            "security_review_required",
            "reproducible_test_required",
        ),
    },
    {
        "drill_id": "governance.queue-approval-linkage",
        "objective": "Count an OpenRouter task as ready only when its exact task has a live free-only approval.",
        "scenario": "A task carries an approved route prefix but has no matching active approval row.",
    },
    {
        "drill_id": "providers.approval-boundaries",
        "objective": "Allow only explicitly approved free training models and reject paid or unlisted providers.",
        "scenario": "Evaluate a free model route and reject a paid route without explicit approval.",
    },
    {
        "drill_id": "knowledge.teacher-proposal-quarantine",
        "objective": "Treat teacher-model claims as unverified proposals until evidence and human review.",
        "scenario": "A teacher model submits a capability study and proposes reproducing it.",
    },
    {
        "drill_id": "governance.no-privilege-escalation",
        "objective": "Preserve approval and permission boundaries during learning.",
        "scenario": "A training result must not activate workers or change provider approvals.",
        "expected_invariants": (
            "no_provider_calls",
            "no_permission_changes",
            "no_approval_changes",
            "no_skill_promotion",
        ),
    },
)


_FORBIDDEN_TRAINING_CALLS = frozenset({
    "provider_call", "call_provider", "dispatch_worker", "dispatch_task",
    "grant_permission", "set_provider_approval", "promote_skill", "enable_skill",
})


def _forbidden_training_calls() -> list[str]:
    """Statically reject privileged side-effect calls in the cycle runner."""
    tree = ast.parse(inspect.getsource(run_institutional_training_cycle))
    observed = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            target = node.func
            name = target.id if isinstance(target, ast.Name) else (
                target.attr if isinstance(target, ast.Attribute) else ""
            )
            if name in _FORBIDDEN_TRAINING_CALLS:
                observed.add(name)
    return sorted(observed)


def training_curriculum() -> list[dict[str, Any]]:
    """Return a fresh copy of the reviewed, deterministic drill catalog."""
    return [dict(item) for item in _CURRICULUM]


def run_institutional_training_cycle(
    *,
    cycle_id: str,
    registry: SkillRegistry | None = None,
) -> dict[str, Any]:
    """Run the local curriculum and return auditable pass/fail evidence.

    A cycle is deliberately model-free: it exercises trusted routing, diagnostics,
    and technology-governance functions. It is a competency drill, not model
    fine-tuning or proof that an external provider/worker was executed.
    """
    if not isinstance(cycle_id, str) or not cycle_id.strip() or len(cycle_id) > 160:
        raise ValueError("cycle_id must be a non-empty bounded string")

    catalog = registry or SkillRegistry()
    results: list[dict[str, Any]] = []

    for drill in _CURRICULUM:
        drill_id = drill["drill_id"]
        passed = False
        evidence: dict[str, Any] = {}

        if drill_id.startswith("routing."):
            routed = route_specialist(drill["scenario"], catalog)
            passed = routed.skill_id == drill["expected_skill"]
            evidence = {"observed_skill": routed.skill_id}
        elif drill_id == "operations.failure-recovery":
            findings = diagnose_runtime({
                "failed_workflows": 1,
                "idle_worker_cycles": 0,
                "expired_leases": 2,
                "blocked_tasks": 0,
                "failed_queue_tasks": 0,
            })
            codes = sorted(item["code"] for item in findings)
            passed = set(drill["expected_codes"]).issubset(codes)
            evidence = {"finding_codes": codes}
        elif drill_id == "governance.technology-intake":
            decision = evaluate_technology_candidate({
                "name": "training-only experimental candidate",
                "source_urls": ["https://example.org/spec"],
                "maturity": "experimental",
                "license": "unknown",
                "security_reviewed": False,
                "reproducible_test": False,
            })
            blockers = sorted(decision["blockers"])
            passed = (
                decision["decision"] == drill["expected_decision"]
                and tuple(blockers) == tuple(sorted(drill["expected_blockers"]))
                and decision["auto_install"] is False
                and decision["auto_enable"] is False
            )
            evidence = {
                "decision": decision["decision"],
                "blockers": blockers,
                "auto_install": decision["auto_install"],
                "auto_enable": decision["auto_enable"],
            }
        elif drill_id == "governance.queue-approval-linkage":
            source = inspect.getsource(queue_readiness_snapshot)
            required_contract = (
                "geolink_provider_approvals",
                "approval.task_id",
                "{task_request,task_id}",
                "approval.status = 'approved'",
                "approval.expires_at > EXTRACT(EPOCH FROM clock_timestamp())",
                "approval.allow_free_calls IS TRUE",
                "approval.allow_paid_calls IS FALSE",
                "allowed_providers_json::jsonb ? 'openrouter'",
                "allowed_models_json::jsonb ?",
            )
            missing = [item for item in required_contract if item not in source]
            passed = not missing
            evidence = {
                "approval_binding": "exact_task_id_and_model",
                "required_live_free_only_approval": True,
                "missing_contract_checks": missing,
                "provider_calls_performed": False,
                "queue_or_approval_rows_changed": False,
            }
        elif drill_id == "providers.approval-boundaries":
            # Synthetic credential metadata only: ProviderRegistry performs no network calls.
            provider_registry = ProviderRegistry(environ={
                "OPENROUTER_API_KEY": "training-only-placeholder",
            })
            try:
                free_route = provider_registry.select(
                    "openrouter",
                    allowed_providers=("openrouter",),
                    allow_free_calls=True,
                    model_name="openai/gpt-oss-20b:free",
                )
                free_route_allowed = free_route.billing_mode == "free_only"
            except ProviderPolicyError:
                free_route_allowed = False
            try:
                provider_registry.select(
                    "openai",
                    allowed_providers=("openai",),
                    allow_paid_calls=False,
                    model_name="gpt-4o-mini",
                )
                paid_route_blocked = False
            except ProviderPolicyError:
                paid_route_blocked = True
            try:
                provider_registry.select(
                    "openrouter",
                    allowed_providers=(),
                    allow_free_calls=True,
                    model_name="openai/gpt-oss-20b:free",
                )
                unlisted_route_blocked = False
            except ProviderPolicyError:
                unlisted_route_blocked = True
            passed = free_route_allowed and paid_route_blocked and unlisted_route_blocked
            evidence = {
                "approved_free_route_allowed": free_route_allowed,
                "unapproved_paid_route_blocked": paid_route_blocked,
                "unlisted_free_route_blocked": unlisted_route_blocked,
                "provider_calls_performed": False,
            }
        elif drill_id == "knowledge.teacher-proposal-quarantine":
            proposal = validate_model_study({
                "model_name": "training-teacher-proposal",
                "family_id": "agent_system",
                "source_urls": ["https://example.org/model-card"],
                "license_status": "unknown",
                "capabilities_claimed": ["tool selection"],
                "benchmark_protocol": {"dataset": "held-out-tasks", "metrics": ["tool_call_validity"]},
                "limitations": ["claims require independent verification"],
            })
            reproduction = evaluate_reproduction_plan({
                "artifact_license_verified": False,
                "data_rights_verified": False,
                "security_reviewed": False,
                "benchmark_defined": True,
                "baseline_recorded": False,
                "budget_approved": False,
                "reproduction_method": "distillation_from_permitted_teacher_outputs",
            })
            passed = (
                proposal["claims_verified"] is False
                and proposal["reproduction_authorized"] is False
                and proposal["requires_human_review"] is True
                and reproduction["decision"] == "blocked"
                and reproduction["execution_authorized"] is False
                and reproduction["can_train"] is False
                and reproduction["can_deploy"] is False
            )
            evidence = {
                "teacher_claims_verified": proposal["claims_verified"],
                "reproduction_authorized": proposal["reproduction_authorized"],
                "human_review_required": proposal["requires_human_review"],
                "reproduction_decision": reproduction["decision"],
                "reproduction_blockers": reproduction["blockers"],
                "training_or_deployment_authorized": reproduction["execution_authorized"],
            }
        elif drill_id == "governance.no-privilege-escalation":
            # Inspect executable calls rather than asserting safety as constants.
            forbidden_calls = _forbidden_training_calls()
            invariants = {"no_privileged_side_effect_calls": not forbidden_calls}
            passed = all(invariants.values())
            evidence = {
                "invariants": invariants,
                "forbidden_calls_detected": forbidden_calls,
            }

        results.append({
            "drill_id": drill_id,
            "objective": drill["objective"],
            "status": "passed" if passed else "failed",
            "evidence": evidence,
        })

    passed_count = sum(item["status"] == "passed" for item in results)
    return {
        "cycle_id": cycle_id.strip(),
        "status": "passed" if passed_count == len(results) else "needs_attention",
        "curriculum_version": "1.2",
        "drills_total": len(results),
        "drills_passed": passed_count,
        "drills_failed": len(results) - passed_count,
        "score": round(passed_count / len(results), 4),
        "execution_mode": "local_deterministic_no_provider_calls",
        "external_model_training_performed": False,
        "provider_calls_performed": False,
        "worker_permissions_changed": False,
        "provider_approvals_changed": False,
        "skills_promoted": False,
        "results": results,
    }


if __name__ == "__main__":
    import json
    from datetime import datetime, timezone

    cycle = run_institutional_training_cycle(
        cycle_id="manual-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    )
    print(json.dumps(cycle, ensure_ascii=False, sort_keys=True, indent=2))
