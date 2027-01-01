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
    allow_workflow_call: bool = False,
) -> dict:
    if not repository or "/" not in repository or not token:
        raise ValueError("GITHUB_REPOSITORY and GITHUB_TOKEN are required")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    results = []
    for filename, component, max_age_hours, execution_step, idle_step in WORKFLOWS:
        base = f"https://api.github.com/repos/{repository}/actions"
        try:
            payload = _get_json(
                f"{base}/workflows/{filename}/runs?per_page=30",
                token, opener,
            )
            allowed_events = {"schedule"}
            if allow_workflow_call:
                allowed_events.add("workflow_call")
            runs = [
                run for run in payload.get("workflow_runs", [])
                if run.get("event", "schedule") in allowed_events
                and run.get("head_branch", "main") == "main"
            ]
            runs.sort(key=lambda run: _parse_time(run["created_at"]), reverse=True)
            if not runs:
                results.append({
                    "component": component, "workflow": filename,
                    "status": "never_observed", "execution_state": "unknown",
                    "last_run_at": None, "conclusion": None, "age_hours": None,
                    "max_age_hours": max_age_hours, "source_event": None,
                })
                continue
            latest = runs[0]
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
            acceptable_execution = execution in {"executed", "idle_no_approved_work"}
            status = "healthy" if fresh and acceptable_execution else (
                "stale" if not fresh else "not_executing"
            )
            results.append({
                "component": component, "workflow": filename,
                "status": status, "execution_state": execution,
                "last_run_at": timestamp.isoformat(),
                "conclusion": latest.get("conclusion"),
                "source_event": latest.get("event", "schedule"),
                "age_hours": round(age, 2),
                "max_age_hours": max_age_hours,
                "run_url": latest.get("html_url"),
            })
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
            results.append({
                "component": component, "workflow": filename,
                "status": "api_error", "execution_state": "unknown",
                "error_type": type(exc).__name__,
                "last_run_at": None, "conclusion": None,
                "age_hours": None, "max_age_hours": max_age_hours, "source_event": None,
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
        "| Component | Status | Execution | Last scheduler run (UTC) | Trigger | Age (h) | Conclusion |",
        "|---|---|---|---:|---:|---|",
    ]
    for item in report["components"]:
        lines.append(
            "| {component} | {status} | {execution_state} | {last_run_at} | {source_event} | {age_hours} | {conclusion} |".format(
                component=item["component"], status=item["status"],
                execution_state=item["execution_state"],
                last_run_at=item.get("last_run_at") or "—",
                source_event=item.get("source_event") or "—",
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
        allow_workflow_call=(
            os.getenv("GEOLINK_CENTRAL_SCHEDULER_EVENT", "").strip() == "schedule"
        ),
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
