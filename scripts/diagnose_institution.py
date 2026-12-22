"""Collect read-only cloud telemetry and emit deterministic institutional diagnostics."""
from __future__ import annotations

import json
import os
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from agent_capability_framework import diagnose_runtime
from postgres_task_queue import PostgreSQLTaskQueue


class _RejectRedirects(HTTPRedirectHandler):
    """Do not forward the read-only GitHub token to a redirected host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def collect_snapshot(*, repository: str, token: str, queue: Any, now: float | None = None) -> dict[str, Any]:
    snapshot: dict[str, Any] = {}
    api_base = os.getenv("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    if repository and token:
        parsed_api = urlsplit(api_base)
        if (parsed_api.scheme != "https" or not parsed_api.netloc
                or parsed_api.username or parsed_api.password or parsed_api.query or parsed_api.fragment):
            snapshot["workflow_telemetry_error"] = "invalid_api_url"
        else:
            request = Request(
                f"{api_base}/repos/{repository}/actions/runs?per_page=30",
                headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
                         "X-GitHub-Api-Version": "2022-11-28"},
            )
            try:
                # A redirect could otherwise carry the read-only bearer token to another host.
                opener = build_opener(_RejectRedirects())
                with opener.open(request, timeout=12) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                runs = payload.get("workflow_runs", []) if isinstance(payload, dict) else []
                snapshot["failed_workflows"] = sum(
                    1 for run in runs if isinstance(run, dict)
                    and run.get("status") == "completed" and run.get("conclusion") == "failure"
                )
                snapshot["workflow_runs_observed"] = len(runs)
            except Exception as exc:
                snapshot["workflow_telemetry_error"] = type(exc).__name__
    jobs = queue.list_jobs(limit=500)
    current = time.time() if now is None else float(now)
    snapshot["failed_queue_tasks"] = sum(1 for job in jobs if job.get("status") == "failed")
    snapshot["queued_tasks"] = sum(1 for job in jobs if job.get("status") == "queued")
    snapshot["running_tasks"] = sum(1 for job in jobs if job.get("status") == "running")
    snapshot["expired_leases"] = sum(
        1 for job in jobs if job.get("status") == "running"
        and isinstance(job.get("lease_until"), (int, float))
        and job["lease_until"] <= current
    )
    snapshot["queue_jobs_observed"] = len(jobs)
    return snapshot


def main() -> int:
    database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
    if not database_url:
        print(json.dumps({"status": "skipped", "reason": "database_not_configured"}))
        return 0
    queue = PostgreSQLTaskQueue(database_url)
    try:
        snapshot = collect_snapshot(
            repository=os.getenv("GITHUB_REPOSITORY", "").strip(),
            token=os.getenv("ACTIONS_READ_TOKEN", "").strip(),
            queue=queue,
        )
        findings = diagnose_runtime(snapshot)
        report = {"status": "observed", "snapshot": snapshot, "findings": findings,
                  "generated_at": int(time.time())}
        encoded = json.dumps(report, ensure_ascii=False, indent=2)
        print(encoded)
        summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write("## GeoLink read-only institutional diagnostics\n\n")
                for finding in findings:
                    handle.write(f"- **{finding['severity']} / {finding['code']}** — {finding['cause']}\n")
                    handle.write(f"  - Action: {finding['action']}\n")
                handle.write("\n")
        return 0
    finally:
        queue.close()


if __name__ == "__main__":
    raise SystemExit(main())
