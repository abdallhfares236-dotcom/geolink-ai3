"""Evidence-driven recurring executive supervision for GeoLink AI3.

This supervisor converts read-only runtime telemetry into a durable executive
cycle and reviewable workforce proposals. It never activates workers or changes
provider permissions.
"""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import json
import os
import re
import time
from typing import Any

from agent_capability_framework import diagnose_runtime
from executive_management import CapabilityGap, ExecutiveManagementKernel
from executive_management_store import ExecutiveManagementStore
from sqlalchemy import create_engine, text
from scripts.diagnose_institution import collect_snapshot
from skill_gap_intelligence import detect_skill_gaps
from sqlalchemy.exc import SQLAlchemyError


DOMAIN_BY_FINDING = {
    "workflow.telemetry_unavailable": "runtime",
    "workflow.failures": "software",
    "queue.telemetry_unavailable": "runtime",
    "workers.idle": "runtime",
    "queue.expired_leases": "runtime",
    "planning.blocked": "architecture",
    "queue.failed_tasks": "runtime",
    "runtime.telemetry_gaps": "runtime",
    "workers.offline": "runtime",
    "workers.stale": "runtime",
    "workers.telemetry_unavailable": "runtime",
}


def gaps_from_diagnostics(
    snapshot: dict[str, Any], findings: list[dict[str, str]]
) -> list[CapabilityGap]:
    """Build gaps only from explicit diagnostic findings and observed evidence."""
    if not isinstance(snapshot, dict) or not isinstance(findings, list):
        raise TypeError("snapshot and findings have invalid types")
    gaps: list[CapabilityGap] = []
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        code = finding.get("code")
        if code == "runtime.no_observed_incident":
            continue
        if not isinstance(code, str) or code not in DOMAIN_BY_FINDING:
            continue
        severity = finding.get("severity", "medium")
        impact = severity if severity in {"low", "medium", "high", "critical"} else "medium"
        evidence = [f"diagnostic:{code}"]
        cause = str(finding.get("cause", "Unclassified operational gap"))[:500]
        if code == "runtime.telemetry_gaps":
            # Counts naturally change between cycles; they are not new evidence
            # that a missing signal has been restored. Fingerprint this gap by
            # the unavailable signal description, not unrelated queue counters.
            evidence.append(f"missing_signals:{cause}")
            if snapshot.get("workflow_telemetry_error"):
                evidence.append("observed:workflow_telemetry_error")
        else:
            for key in (
                "failed_workflows", "workflow_runs_observed", "failed_queue_tasks",
                "queued_tasks", "running_tasks", "expired_leases", "queue_jobs_observed",
                "worker_handlers_registered", "worker_handlers_online",
                "worker_handlers_stale", "worker_runtime_processes_online",
            ):
                value = snapshot.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    evidence.append(f"observed:{key}={value}")
            if snapshot.get("workflow_telemetry_error"):
                evidence.append("observed:workflow_telemetry_error")
        action = str(finding.get("action", "Investigate with read-only evidence"))[:500]
        slug = re.sub(r"[^a-z0-9_-]+", "-", code.casefold()).strip("-")[:40]
        gaps.append(CapabilityGap(
            gap_id=f"observed-{slug}",
            domain=DOMAIN_BY_FINDING[code],
            symptom=f"{cause} Recommended next action: {action}",
            evidence=tuple(dict.fromkeys(evidence)),
            impact=impact,
        ))
    return gaps


def load_skill_gap_evaluation_reports(engine: Any) -> dict[str, Any]:
    """Read bounded operational outcomes without initializing or mutating the ledger."""
    query = """
        SELECT
            agent_id,
            COUNT(*) AS observed_execution_samples,
            COUNT(*) FILTER (WHERE passed IS TRUE) AS observed_execution_successes,
            COUNT(*) FILTER (WHERE passed IS FALSE) AS observed_execution_failures
        FROM geolink_agent_evaluation_evidence
        WHERE source IN ('production_task', 'mock_simulation')
        GROUP BY agent_id
        ORDER BY agent_id
        LIMIT 200
    """
    try:
        with engine.connect() as connection:
            rows = connection.execute(text(query)).mappings().all()
    except SQLAlchemyError as exc:
        return {
            "status": "unavailable",
            "reports": [],
            "error_type": type(exc).__name__,
        }
    reports = []
    for row in rows:
        samples = int(row["observed_execution_samples"])
        successes = int(row["observed_execution_successes"])
        failures = int(row["observed_execution_failures"])
        reports.append({
            "agent_id": str(row["agent_id"]),
            "observed_execution_samples": samples,
            "observed_execution_successes": successes,
            "observed_execution_failures": failures,
            "observed_execution_success_rate": successes / samples if samples else None,
            "observed_execution_unverified_samples": samples,
            "verified_samples": 0,
        })
    return {"status": "available", "reports": reports, "error_type": None}


def skill_gap_capability_gaps(reports: list[dict[str, Any]]) -> tuple[list[CapabilityGap], dict[str, Any]]:
    """Convert low-confidence operational signals into bounded executive benchmark work."""
    analysis = detect_skill_gaps(reports)
    gaps = []
    for recommendation in analysis["recommendations"]:
        worker_id = recommendation["worker_id"]
        skill_id = recommendation["skill_id"]
        rate = recommendation["observed_success_rate"]
        samples = recommendation["observed_samples"]
        slug = re.sub(r"[^a-z0-9_-]+", "-", worker_id.casefold()).strip("-")[:48]
        evidence = (
            "signal:unverified_operational_telemetry",
            f"worker:{worker_id}",
            f"skill:{skill_id}",
            f"observed_samples:{samples}",
            f"observed_success_rate:{rate:.6f}",
            "verified_promotion_samples:0",
        )
        gaps.append(CapabilityGap(
            gap_id=f"skill-gap-{slug}",
            domain="evaluation",
            symptom=(
                f"Worker {worker_id} has a sustained observed success rate of "
                f"{rate:.3f} across {samples} execution samples for skill {skill_id}. "
                "Design and run a controlled, independently scored benchmark before "
                "any skill change or worker training."
            ),
            evidence=evidence,
            impact=recommendation["severity"],
        ))
    return gaps, analysis


def supervise_snapshot(
    snapshot: dict[str, Any],
    *,
    cycle_id: str,
    store: ExecutiveManagementStore,
    evaluation_reports: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Persist one idempotent executive cycle and its reviewable workforce proposals."""
    if not isinstance(cycle_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", cycle_id):
        raise ValueError("cycle_id must be a stable 1-160 character identifier")
    findings = diagnose_runtime(snapshot)
    gaps = gaps_from_diagnostics(snapshot, findings)
    skill_gaps, skill_gap_analysis = skill_gap_capability_gaps(evaluation_reports or [])
    gaps.extend(skill_gaps)
    kernel = ExecutiveManagementKernel()
    directive = (
        "Recurring executive supervision: inspect the supplied read-only telemetry, "
        "prioritize evidence-backed incidents, assign bounded specialist work, and "
        "carry unresolved capability gaps into the next review. Do not spend money, "
        "change permissions, activate workers, or deploy."
    )
    cycle = kernel.plan_cycle(directive, gaps)
    record = kernel.as_record(cycle)
    # Stable timestamp makes replay of the same scheduled run byte-for-byte idempotent.
    record["generated_at"] = str(snapshot.get("generated_at", cycle.generated_at))
    cycle_result = store.record_cycle(cycle_id, record)
    proposals = []
    for gap in gaps:
        proposal = kernel.propose_workforce(gap)
        fingerprint_payload = {
            "domain": gap.domain,
            "symptom": gap.symptom,
            "evidence": list(gap.evidence),
            "impact": gap.impact,
        }
        fingerprint = sha256(json.dumps(
            fingerprint_payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")).hexdigest()[:12]
        proposal_id = f"staff-{gap.gap_id}-{fingerprint}"[:160]
        proposal = replace(proposal, proposal_id=proposal_id)
        payload = {
            "proposal_id": proposal.proposal_id,
            "role": proposal.role,
            "mission": proposal.mission,
            "required_skills": list(proposal.required_skills),
            "acceptance_tests": list(proposal.acceptance_tests),
            "evidence": list(proposal.evidence),
            "status": "proposed",
            "requires_human_approval": True,
            "activation_performed": False,
        }
        # The same observed gap can appear in many six-hour cycles. Reuse its
        # evidence fingerprint so identical unresolved work is not spammed into
        # the human inbox; changed evidence creates a distinct review proposal.
        existing = store.get_workforce_proposal(proposal_id)
        if existing is None:
            proposals.append(store.record_workforce_proposal(proposal_id, payload))
        else:
            proposals.append({"record_id": proposal_id, "stored": False, "existing": True})
    return {
        "status": "recorded",
        "cycle_id": cycle_id,
        "finding_count": len(findings),
        "gap_count": len(gaps),
        "skill_gap_recommendation_count": skill_gap_analysis["recommendation_count"],
        "skill_gap_analysis": skill_gap_analysis,
        "work_item_count": len(cycle.work_items),
        "escalations": list(cycle.escalations),
        "cycle": cycle_result,
        "workforce_proposals": proposals,
        "activation_performed": False,
    }


def executive_dispatch_block_reason(
    snapshot: dict[str, Any],
    *,
    planner_enabled: bool,
) -> str | None:
    """Require planner availability and observable worker presence before enqueue."""
    if planner_enabled is not True:
        return "cloud_planner_disabled"
    if not isinstance(snapshot, dict) or snapshot.get("worker_presence_observed") is not True:
        return "worker_presence_unavailable"
    return None


def dispatch_cycle_work_items(
    cycle_id: str,
    cycle: dict[str, Any],
    *,
    database_url: str,
    runtime_factory: Any | None = None,
) -> dict[str, Any]:
    """Submit executive work items through the existing governed PostgreSQL planner.

    This only enqueues durable specialist tasks. It does not execute model calls,
    authorize providers, approve spending, or start worker processes.
    """
    if not isinstance(cycle_id, str) or not cycle_id.strip() or len(cycle_id) > 160:
        raise ValueError("cycle_id must be a non-empty stable identifier")
    if not isinstance(cycle, dict):
        raise TypeError("cycle must be an object")
    work_items = cycle.get("work_items", [])
    if not isinstance(work_items, (list, tuple)):
        raise ValueError("cycle work_items must be a list")
    if not work_items:
        return {"status": "no_work_items", "submitted": False}
    if len(work_items) > 20:
        raise ValueError("executive work item count exceeds the planner bound")
    if not isinstance(database_url, str) or not database_url.startswith(
        ("postgresql://", "postgresql+psycopg://", "postgres://")
    ):
        raise ValueError("a shared PostgreSQL database URL is required")

    from cloud_planner_service import (
        PLANNER_TEAM_ID, build_goal_steps, build_runtime, encode_goal,
    )
    factory = runtime_factory or build_runtime
    objective = str(cycle.get("directive", "Evidence-backed executive work"))[:2000]
    dispatch_material = json.dumps(
        {
            "cycle_id": cycle_id,
            "directive": objective,
            "work_items": work_items,
        },
        ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"),
    )
    # A rerun of the same supervision cycle reuses its goal, while a later cycle
    # gets a fresh goal even when it produces an identical work plan.
    goal_id = "geolink-institution-exec-" + sha256(dispatch_material.encode("utf-8")).hexdigest()[:16]
    from agent_capability_framework import SkillRegistry
    skill_id_by_worker = {
        item["worker_id"]: item["skill_id"]
        for item in SkillRegistry().list_skills()
    }
    normalized_items: list[dict[str, Any]] = []
    item_by_id: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(work_items, start=1):
        if not isinstance(item, dict):
            raise ValueError("executive work item must be an object")
        work_id = item.get("work_id", f"work-item-{index}")
        if not isinstance(work_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", work_id):
            raise ValueError("executive work item ID is invalid")
        if work_id in item_by_id:
            raise ValueError("executive work item IDs must be unique")
        dependencies = item.get("depends_on", ())
        if (not isinstance(dependencies, (list, tuple))
                or any(not isinstance(value, str) or not value.strip() for value in dependencies)
                or len(set(dependencies)) != len(dependencies)):
            raise ValueError("executive work item dependencies are invalid")
        work_objective = item.get("objective")
        acceptance = item.get("acceptance_criteria", [])
        if not isinstance(work_objective, str) or not work_objective.strip():
            raise ValueError("executive work item objective is required")
        if not isinstance(acceptance, (list, tuple)) or any(
            not isinstance(value, str) or not value.strip() for value in acceptance
        ):
            raise ValueError("executive work item acceptance criteria are invalid")
        normalized = {
            "work_id": work_id,
            "depends_on": list(dependencies),
            "objective": work_objective.strip(),
            "acceptance": [value.strip() for value in acceptance],
            "specialist": item.get("specialist"),
        }
        normalized_items.append(normalized)
        item_by_id[work_id] = normalized

    # Topologically order the executive portfolio so every dependency is earlier
    # in the encoded DAG. Reject unknown references and cycles before opening the
    # runtime or writing anything to PostgreSQL.
    known_ids = set(item_by_id)
    for item in normalized_items:
        if any(dependency not in known_ids for dependency in item["depends_on"]):
            raise ValueError("executive work item dependency references an unknown work ID")
    ordered_items: list[dict[str, Any]] = []
    remaining = list(normalized_items)
    emitted: set[str] = set()
    while remaining:
        ready = [item for item in remaining if set(item["depends_on"]).issubset(emitted)]
        if not ready:
            raise ValueError("executive work item dependency graph contains a cycle")
        for item in ready:
            ordered_items.append(item)
            emitted.add(item["work_id"])
            remaining.remove(item)

    step_id_by_work_id = {
        item["work_id"]: f"work_{index:02d}"
        for index, item in enumerate(ordered_items, start=1)
    }
    steps = []
    for item in ordered_items:
        task_objective = (
            item["objective"] + " Acceptance criteria: "
            + "; ".join(item["acceptance"])
        )[:1000]
        step = {
            "id": step_id_by_work_id[item["work_id"]],
            "objective": task_objective,
            "depends_on": [
                step_id_by_work_id[dependency] for dependency in item["depends_on"]
            ],
        }
        assigned_worker = item["specialist"]
        if assigned_worker is not None:
            if not isinstance(assigned_worker, str) or assigned_worker not in skill_id_by_worker:
                raise ValueError("executive specialist must map to a trusted registered worker")
            step["skill_id"] = skill_id_by_worker[assigned_worker]
        steps.append(step)

    queue, planner = factory(database_url)
    try:
        encoded = encode_goal(
            goal_id, objective, steps, planner_strategy="deterministic",
        )
        result = planner.create_goal(goal_id, encoded, PLANNER_TEAM_ID, build_goal_steps)
        return {
            "status": result.get("status", "accepted"),
            "goal_id": goal_id,
            "source_cycle_id": cycle_id,
            "step_count": len(steps),
            "submitted": True,
            "execution_mode": "durable_queue_only",
            "provider_calls_performed": False,
            "worker_processes_started": False,
        }
    finally:
        planner.close()
        queue.close()


def main() -> int:
    if os.getenv("GEOLINK_ENABLE_EXECUTIVE_SUPERVISOR", "").strip().lower() != "true":
        print(json.dumps({"status": "skipped", "reason": "supervisor_feature_flag_disabled"}))
        return 0
    database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
    if not database_url:
        print(json.dumps({"status": "skipped", "reason": "database_not_configured"}))
        return 0
    if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
        print(json.dumps({"status": "error", "reason": "postgresql_required"}))
        return 1
    normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace(
        "postgresql://", "postgresql+psycopg://", 1
    )
    # Do not instantiate PostgreSQLTaskQueue here: its constructor performs DDL and
    # list_jobs may materialize task payloads. Executive observation uses a bounded,
    # read-only aggregate snapshot through a plain SQLAlchemy engine.
    engine = create_engine(
        normalized, pool_pre_ping=True, pool_timeout=5,
        connect_args={"connect_timeout": 5}, future=True,
    )
    try:
        snapshot = collect_snapshot(
            repository=os.getenv("GITHUB_REPOSITORY", "").strip(),
            token=os.getenv("ACTIONS_READ_TOKEN", "").strip(),
            queue=engine,
        )
        snapshot["generated_at"] = int(time.time())
        cycle_id = os.getenv("GEOLINK_SUPERVISION_CYCLE_ID", "").strip()
        if not cycle_id:
            cycle_id = f"github-actions-{os.getenv('GITHUB_RUN_ID', 'manual')}-{os.getenv('GITHUB_RUN_ATTEMPT', '1')}"
        store = ExecutiveManagementStore(engine)
        skill_gap_telemetry = load_skill_gap_evaluation_reports(engine)
        result = supervise_snapshot(
            snapshot, cycle_id=cycle_id, store=store,
            evaluation_reports=skill_gap_telemetry["reports"],
        )
        result["skill_gap_telemetry"] = {
            "status": skill_gap_telemetry["status"],
            "agent_reports": len(skill_gap_telemetry["reports"]),
            "error_type": skill_gap_telemetry["error_type"],
        }
        dispatch_enabled = os.getenv(
            "GEOLINK_ENABLE_EXECUTIVE_DISPATCH", ""
        ).strip().lower() in {"1", "true", "yes"}
        planner_enabled = os.getenv(
            "GEOLINK_ENABLE_CLOUD_PLANNER", ""
        ).strip().lower() in {"1", "true", "yes"}
        block_reason = executive_dispatch_block_reason(
            snapshot, planner_enabled=planner_enabled,
        )
        if dispatch_enabled and block_reason is None:
            result["dispatch"] = dispatch_cycle_work_items(
                cycle_id, result["cycle"], database_url=database_url,
            )
            if result["dispatch"].get("submitted") is True:
                # Persist only stable receipt fields. Transient planner status may
                # change on replay (created/existing), while the goal identity and
                # execution boundary must remain byte-for-byte idempotent.
                result["dispatch_persistence"] = store.record_dispatch(cycle_id, {
                    "goal_id": result["dispatch"]["goal_id"],
                    "source_cycle_id": cycle_id,
                    "step_count": result["dispatch"]["step_count"],
                    "execution_mode": result["dispatch"]["execution_mode"],
                    "submitted": True,
                    "provider_calls_performed": False,
                    "worker_processes_started": False,
                })
        elif dispatch_enabled:
            result["dispatch"] = {
                "status": "blocked",
                "reason": block_reason,
                "submitted": False,
            }
        else:
            result["dispatch"] = {
                "status": "disabled",
                "reason": "set GEOLINK_ENABLE_EXECUTIVE_DISPATCH=true after worker/provider readiness review",
                "submitted": False,
            }
        result["snapshot"] = snapshot
        print(json.dumps(result, ensure_ascii=False, indent=2))
        summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write("## GeoLink executive supervision\n\n")
                handle.write(f"- Findings: {result['finding_count']}\n")
                handle.write(f"- Capability gaps: {result['gap_count']}\n")
                handle.write(f"- Skill-gap benchmark proposals: {result['skill_gap_recommendation_count']}\n")
                telemetry = result.get('skill_gap_telemetry', {})
                handle.write(f"- Skill-gap telemetry: {telemetry.get('status', 'not_reported')}\n")
                handle.write(f"- Assigned work items: {result['work_item_count']}\n")
                dispatch = result.get("dispatch", {})
                handle.write(f"- Executive dispatch: {dispatch.get('status', 'unknown')}\n")
                if dispatch.get("goal_id"):
                    handle.write("- Planner goal: `" + dispatch["goal_id"] + "`\n")
                    handle.write(f"- Enqueued specialist steps: {dispatch.get('step_count', 0)}\n")
                if result.get("dispatch_persistence"):
                    handle.write("- Dispatch receipt: **persisted in PostgreSQL**\n")
                handle.write("- Worker activation: **not performed by supervisor**\n")
                if result["workforce_proposals"]:
                    handle.write("\n### Workforce review inbox\n")
                    for item in result["workforce_proposals"]:
                        proposal_id = item.get("record_id")
                        if isinstance(proposal_id, str):
                            state = "existing" if item.get("existing") else "new"
                            handle.write("- `" + proposal_id + "` (" + state + ")\n")
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
