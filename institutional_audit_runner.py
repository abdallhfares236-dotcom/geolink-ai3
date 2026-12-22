"""Fail-closed, read-only institutional audit report builder.

This module consumes already-collected telemetry; it never connects to services,
executes repairs, installs packages, or changes repository/runtime state.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SEVERITIES = {"critical": 4, "high": 3, "medium": 2, "low": 1}


def _finding(code: str, severity: str, confidence: str, evidence: str, action: str) -> dict[str, str]:
    return {"code": code, "severity": severity, "confidence": confidence,
            "evidence": evidence, "recommended_action": action, "mutation": "none"}


def _classify_count_metrics(
    section: str,
    values: dict[str, Any],
    metrics: tuple[tuple[str, str, str], ...],
) -> list[dict[str, str]]:
    """Require explicit, valid counters before treating a telemetry section as healthy."""
    findings: list[dict[str, str]] = []
    for key, severity, action in metrics:
        value = values.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            findings.append(_finding(
                f"invalid_{section}_metric_{key}", "high", "high",
                f"{section}.{key} is missing or is not a non-negative integer",
                "Repair the read-only telemetry contract; keep the section unhealthy.",
            ))
        elif value:
            findings.append(_finding(
                f"{section}_{key}", severity, "high", f"{section}.{key}={value}", action,
            ))
    return findings


def build_report(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Classify observable gaps. Missing or malformed telemetry is never healthy."""
    if not isinstance(snapshot, dict):
        raise TypeError("snapshot must be an object")
    findings: list[dict[str, str]] = []
    required = ("queue", "workers", "approvals", "budgets", "workflows")
    for section in required:
        value = snapshot.get(section)
        if not isinstance(value, dict) or value.get("observed") is not True:
            findings.append(_finding(
                f"telemetry_missing_{section}", "high", "high",
                f"{section} telemetry absent, malformed, or not explicitly observed",
                f"Restore read-only {section} telemetry; do not infer a healthy state.",
            ))

    queue = snapshot.get("queue")
    if isinstance(queue, dict) and queue.get("observed") is True:
        findings.extend(_classify_count_metrics("queue", queue, (
            ("failed_tasks", "high", "Inspect failure evidence and add a regression test."),
            ("expired_leases", "high", "Reconcile expired ownership using fenced recovery."),
            ("stale_owner_writes", "critical", "Block stale-owner writes inside the transaction."),
        )))

    workers = snapshot.get("workers")
    if isinstance(workers, dict) and workers.get("observed") is True:
        findings.extend(_classify_count_metrics("workers", workers, (
            ("expired_presence_leases", "high", "Review worker heartbeat and lease renewal."),
            ("fencing_rejections", "medium", "Review stale-worker attempts and fencing telemetry."),
        )))

    approvals = snapshot.get("approvals")
    if isinstance(approvals, dict) and approvals.get("observed") is True:
        findings.extend(_classify_count_metrics("approvals", approvals, (
            ("expired_approvals", "high", "Reconcile expired approvals before allowing task claims."),
            ("revoked_task_routes", "high", "Verify revoked tasks are demoted before worker claims."),
            ("unapproved_claims", "critical", "Stop the affected worker route and inspect approval enforcement."),
        )))

    budgets = snapshot.get("budgets")
    if isinstance(budgets, dict) and budgets.get("observed") is True:
        findings.extend(_classify_count_metrics("budgets", budgets, (
            ("exhausted_budgets", "medium", "Keep exhausted tasks blocked until an authorized budget decision."),
            ("over_budget_tasks", "critical", "Block execution and investigate the budget enforcement boundary."),
            ("unknown_cost_tasks", "medium", "Keep cost unknown; do not infer free execution or grant paid access."),
        )))

    workflows = snapshot.get("workflows")
    if isinstance(workflows, dict) and workflows.get("observed") is True:
        findings.extend(_classify_count_metrics("workflows", workflows, (
            ("failed_runs", "high", "Inspect workflow and job logs before changing code."),
        )))

    findings.sort(key=lambda item: (-SEVERITIES[item["severity"]], item["code"]))
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "attention_required" if findings else "observed_no_findings",
        "finding_count": len(findings),
        "findings": findings,
        "safety": {
            "read_only": True, "auto_remediation": False, "secrets_access": False,
            "paid_calls": False, "production_mutation": False,
            "missing_telemetry_is_healthy": False,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="JSON snapshot produced by an authorized read-only collector")
    parser.add_argument("--output", type=Path, help="Optional JSON report destination")
    args = parser.parse_args(argv)
    try:
        snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
        report = build_report(snapshot)
        encoded = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.write_text(encoded, encoding="utf-8")
        else:
            sys.stdout.write(encoded)
        return 0
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        print(json.dumps({"status": "invalid_input", "error": type(exc).__name__}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
