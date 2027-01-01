"""Read-only observability for GeoLink's scheduled cloud workflows.

Reports both schedule freshness and the actual execution step. Ephemeral
scheduled sessions are not represented as a permanently running 24/7 service.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

WORKFLOWS = (
    # Planner and worker run every five minutes; three missed intervals degrade health.
    ("cloud-planner-session.yml", "planner", 0.25, "Process one bounded planner cycle", None),
    ("free-model-cloud-worker.yml", "worker", 0.25, "Process only task-approved free-model work",
     "Confirm idle worker session"),
    # The executive supervisor is scheduled every six hours; allow two hours of slack.
    ("executive-supervisor.yml", "executive_supervisor", 8, "Run bounded executive supervision", None),
)


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("GitHub timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _get_json(url: str, token: str, opener) -> dict:
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with opener(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def _execution_state(jobs: list, execution_step: str, idle_step: str | None, run_conclusion: str | None = None) -> str:
    steps = {
        step.get("name"): step
        for job in jobs
        for step in (job.get("steps") or [])
        if isinstance(step, dict)
    }
    target = steps.get(execution_step)
    if target is None:
        return "unknown"
    status = target.get("status")
    conclusion = target.get("conclusion")
    if status == "in_progress":
        return "executing"
    if conclusion == "success":
        return "executed"
    if conclusion == "failure":
        return "execution_failed"
    if conclusion == "skipped":
        idle = steps.get(idle_step) if idle_step else None
        if idle and idle.get("conclusion") == "success":
            return "idle_no_approved_work"
        if run_conclusion == "failure":
            return "preflight_failed"
        return "not_executed"
    return "unknown"


def inspect_scheduled_workflows(
    repository: str,
    token: str,
    *,
    now: datetime | None = None,
    opener=urlopen,
) -> dict:
    if not repository or "/" not in repository or not token:
        raise ValueError("GITHUB_REPOSITORY and GITHUB_TOKEN are required")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    base = f"https://api.github.com/repos/{repository}/actions"
    results = []

    # Only a main-branch central scheduler run with event=schedule establishes
    # recurring intent. Push/manual bootstrap runs never count.
    try:
        parent_payload = _get_json(
            f"{base}/workflows/cloud-control-plane-scheduler.yml/runs?event=schedule&per_page=10",
            token, opener,
        )
        parent_runs = [
            run for run in parent_payload.get("workflow_runs", [])
            if run.get("event") == "schedule" and run.get("head_branch") == "main"
        ]
        parent_runs.sort(key=lambda run: run.get("created_at", ""), reverse=True)
        parent = parent_runs[0] if parent_runs else None
        parent_time = _parse_time(parent["created_at"]) if parent else None
        parent_age = (
            max(0.0, (current - parent_time).total_seconds() / 3600)
            if parent_time else None
        )
        parent_jobs = []
        if parent:
            jobs_payload = _get_json(
                f"{base}/runs/{parent['id']}/jobs?per_page=100", token, opener,
            )
            parent_jobs = jobs_payload.get("jobs", [])
        parent_job_conclusions = {
            job.get("name"): job.get("conclusion") for job in parent_jobs
        }
        parent_ok = bool(
            parent and parent.get("conclusion") == "success"
            and parent_job_conclusions.get("Run one bounded planner session") == "success"
            and parent_job_conclusions.get("Run one bounded task-approved worker session") == "success"
        )
        results.append({
            "component": "central_scheduler",
            "workflow": "cloud-control-plane-scheduler.yml",
            "status": "healthy" if parent and parent_age <= 0.25 and parent_ok else (
                "stale" if not parent or parent_age is None or parent_age > 0.25
                else "not_executing"
            ),
            "execution_state": "executed" if parent_ok else "not_executed",
            "last_run_at": parent_time.isoformat() if parent_time else None,
            "conclusion": parent.get("conclusion") if parent else None,
            "age_hours": round(parent_age, 2) if parent_age is not None else None,
            "max_age_hours": 0.25,
            "run_url": parent.get("html_url") if parent else None,
        })
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
        parent = None
        parent_time = None
        results.append({
            "component": "central_scheduler",
            "workflow": "cloud-control-plane-scheduler.yml",
            "status": "api_error", "execution_state": "unknown",
            "error_type": type(exc).__name__, "last_run_at": None,
            "conclusion": None, "age_hours": None, "max_age_hours": 0.25,
        })

    for filename, component, max_age_hours, execution_step, idle_step in WORKFLOWS:
        try:
            candidates = []
            if parent_time and parent:
                child_payload = _get_json(
                    f"{base}/workflows/{filename}/runs?event=workflow_call&per_page=20",
                    token, opener,
                )
                child_runs = [
                    run for run in child_payload.get("workflow_runs", [])
                    if run.get("event") == "workflow_call" and run.get("head_branch") == "main"
                ]
                for child in child_runs:
                    child_time = _parse_time(child["created_at"])
                    if abs((child_time - parent_time).total_seconds()) <= 600:
                        item = dict(child)
                        item["_source_event"] = "workflow_call"
                        item["_parent_run_id"] = parent["id"]
                        candidates.append(item)
            else:
                # Legacy direct schedules remain visible only when there is no
                # central scheduled parent. They cannot mask a broken central run.
                direct_payload = _get_json(
                    f"{base}/workflows/{filename}/runs?event=schedule&per_page=10",
                    token, opener,
                )
                candidates.extend(
                    run for run in direct_payload.get("workflow_runs", [])
                    if run.get("event") == "schedule" and run.get("head_branch") == "main"
                )
            for run in candidates:
                run.setdefault("_source_event", "schedule")
                run.setdefault("_parent_run_id", None)
            candidates.sort(key=lambda run: run.get("created_at", ""), reverse=True)
            if not candidates:
                results.append({
                    "component": component, "workflow": filename,
                    "status": "never_observed", "execution_state": "unknown",
                    "last_run_at": None, "conclusion": None, "age_hours": None,
                    "max_age_hours": max_age_hours,
                })
                continue
            latest = candidates[0]
            timestamp = _parse_time(latest["created_at"])
            age = max(0.0, (current - timestamp).total_seconds() / 3600)
            jobs_payload = _get_json(
                f"{base}/runs/{latest['id']}/jobs?per_page=100", token, opener,
            )
            execution = _execution_state(
                jobs_payload.get("jobs", []), execution_step, idle_step,
                latest.get("conclusion"),
            )
            fresh = age <= max_age_hours
            acceptable = execution in {"executed", "idle_no_approved_work"}
            status = "healthy" if fresh and acceptable else (
                "stale" if not fresh else "not_executing"
            )
            results.append({
                "component": component, "workflow": filename,
                "status": status, "execution_state": execution,
                "source_event": latest["_source_event"],
                "parent_scheduler_run_id": latest["_parent_run_id"],
                "last_run_at": timestamp.isoformat(),
                "conclusion": latest.get("conclusion"),
                "age_hours": round(age, 2), "max_age_hours": max_age_hours,
                "run_url": latest.get("html_url"),
            })
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
            results.append({
                "component": component, "workflow": filename,
                "status": "api_error", "execution_state": "unknown",
                "error_type": type(exc).__name__,
                "last_run_at": None, "conclusion": None,
                "age_hours": None, "max_age_hours": max_age_hours,
            })

    healthy = all(item["status"] == "healthy" for item in results)
    return {
        "checked_at": current.isoformat(),
        "status": "healthy" if healthy else "degraded",
        "scope": "scheduled GitHub Actions execution; not proof of a resident 24/7 daemon",
        "components": results,
    }

def render_markdown(report: dict) -> str:
    lines = [
        "## GeoLink scheduled operations",
        "",
        f"- Overall: **{report['status']}**",
        f"- Checked at: {report['checked_at']}",
        f"- Scope: {report['scope']}",
        "",
        "| Component | Status | Execution | Trigger | Last scheduled run (UTC) | Age (h) | Conclusion |",
        "|---|---|---|---|---:|---:|---|",
    ]
    for item in report["components"]:
        lines.append(
            "| {component} | {status} | {execution_state} | {trigger} | {last_run_at} | {age_hours} | {conclusion} |".format(
                component=item["component"], status=item["status"],
                execution_state=item["execution_state"],
                trigger=item.get("source_event") or "schedule",
                last_run_at=item.get("last_run_at") or "—",
                age_hours=item.get("age_hours") if item.get("age_hours") is not None else "—",
                conclusion=item.get("conclusion") or item.get("error_type") or "—",
            )
        )
    lines.extend(["", "> Scheduled sessions are not equivalent to continuous 24/7 service."])
    return "\n".join(lines) + "\n"


def main() -> int:
    report = inspect_scheduled_workflows(
        os.getenv("GITHUB_REPOSITORY", ""),
        os.getenv("GITHUB_TOKEN", ""),
    )
    rendered = render_markdown(report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    summary = os.getenv("GITHUB_STEP_SUMMARY", "")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(rendered)
    return 0 if report["status"] == "healthy" else 1


if __name__ == "__main__":
    raise SystemExit(main())
