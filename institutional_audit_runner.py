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
        for key, severity, action in (
            ("failed_tasks", "high", "Inspect failure evidence and add a regression test."),
            ("expired_leases", "high", "Reconcile expired ownership using fenced recovery."),
            ("stale_owner_writes", "critical", "Block stale-owner writes inside the transaction."),
        ):
            value = queue.get(key)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                findings.append(_finding(f"invalid_queue_metric_{key}", "high", "high",
                                         f"queue.{key} is not a non-negative integer",
                                         "Repair telemetry contract; retain fail-closed status."))
            elif value:
                findings.append(_finding(f"queue_{key}", severity, "high",
                                         f"queue.{key}={value}", action))
    workers = snapshot.get("workers")
    if isinstance(workers, dict) and workers.get("observed") is True:
        for key in ("expired_presence_leases", "fencing_rejections"):
            value = workers.get(key)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                findings.append(_finding(f"invalid_worker_metric_{key}", "high", "high",
                                         f"workers.{key} is invalid",
                                         "Fix the worker telemetry contract."))
            elif value:
                findings.append(_finding(f"workers_{key}", "high", "high",
                                         f"workers.{key}={value}",
                                         "Review lease renewal and fencing behavior."))
    workflows = snapshot.get("workflows")
    if isinstance(workflows, dict) and workflows.get("observed") is True:
        failed = workflows.get("failed_runs")
        if not isinstance(failed, int) or isinstance(failed, bool) or failed < 0:
            findings.append(_finding("invalid_workflow_failed_runs", "high", "high",
                                     "workflows.failed_runs is invalid",
                                     "Repair workflow telemetry; do not treat absent jobs as success."))
        elif failed:
            findings.append(_finding("workflow_failures", "high", "high",
                                     f"workflows.failed_runs={failed}",
                                     "Inspect run and job logs before changing code."))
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
