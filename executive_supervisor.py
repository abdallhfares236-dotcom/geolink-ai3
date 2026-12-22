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
from sqlalchemy import create_engine
from scripts.diagnose_institution import collect_snapshot


DOMAIN_BY_FINDING = {
    "workflow.failures": "software",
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


def supervise_snapshot(
    snapshot: dict[str, Any],
    *,
    cycle_id: str,
    store: ExecutiveManagementStore,
) -> dict[str, Any]:
    """Persist one idempotent executive cycle and its reviewable workforce proposals."""
    if not isinstance(cycle_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", cycle_id):
        raise ValueError("cycle_id must be a stable 1-160 character identifier")
    findings = diagnose_runtime(snapshot)
    gaps = gaps_from_diagnostics(snapshot, findings)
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
        "work_item_count": len(cycle.work_items),
        "escalations": list(cycle.escalations),
        "cycle": cycle_result,
        "workforce_proposals": proposals,
        "activation_performed": False,
    }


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
        result = supervise_snapshot(snapshot, cycle_id=cycle_id, store=store)
        result["snapshot"] = snapshot
        print(json.dumps(result, ensure_ascii=False, indent=2))
        summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write("## GeoLink executive supervision\n\n")
                handle.write(f"- Findings: {result['finding_count']}\n")
                handle.write(f"- Capability gaps: {result['gap_count']}\n")
                handle.write(f"- Assigned work items: {result['work_item_count']}\n")
                handle.write("- Workforce activation: **not performed**\n")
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
