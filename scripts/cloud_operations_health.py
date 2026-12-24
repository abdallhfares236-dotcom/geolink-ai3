"""Read-only observability for GeoLink's scheduled cloud workflows.

This reports GitHub Actions schedule activity; it does not claim that an
ephemeral scheduled runner is a permanently running 24/7 service.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

WORKFLOWS = (
    ("cloud-planner-session.yml", "planner", 3),
    ("free-model-cloud-worker.yml", "worker", 3),
    ("executive-supervisor.yml", "executive_supervisor", 14),
)


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("GitHub timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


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
    results = []
    for filename, component, max_age_hours in WORKFLOWS:
        url = (
            f"https://api.github.com/repos/{repository}/actions/workflows/"
            f"{filename}/runs?event=schedule&per_page=1"
        )
        request = Request(url, headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        try:
            with opener(request, timeout=15) as response:
                payload = json.loads(response.read().decode("utf-8"))
            runs = payload.get("workflow_runs", [])
            if not runs:
                results.append({
                    "component": component, "workflow": filename,
                    "status": "never_observed", "last_run_at": None,
                    "conclusion": None, "age_hours": None,
                    "max_age_hours": max_age_hours,
                })
                continue
            latest = runs[0]
            timestamp = _parse_time(latest["created_at"])
            age = max(0.0, (current - timestamp).total_seconds() / 3600)
            results.append({
                "component": component, "workflow": filename,
                "status": "observed_recently" if age <= max_age_hours else "stale",
                "last_run_at": timestamp.isoformat(),
                "conclusion": latest.get("conclusion"),
                "age_hours": round(age, 2),
                "max_age_hours": max_age_hours,
                "run_url": latest.get("html_url"),
            })
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
            results.append({
                "component": component, "workflow": filename,
                "status": "api_error", "error_type": type(exc).__name__,
                "last_run_at": None, "conclusion": None,
                "age_hours": None, "max_age_hours": max_age_hours,
            })
    healthy = all(item["status"] == "observed_recently" for item in results)
    return {
        "checked_at": current.isoformat(),
        "status": "healthy" if healthy else "degraded",
        "scope": "scheduled GitHub Actions activity; not proof of a resident 24/7 daemon",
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
        "| Component | Status | Last scheduled run (UTC) | Age (h) | Conclusion |",
        "|---|---|---:|---:|---|",
    ]
    for item in report["components"]:
        lines.append(
            "| {component} | {status} | {last_run_at} | {age_hours} | {conclusion} |".format(
                component=item["component"], status=item["status"],
                last_run_at=item.get("last_run_at") or "—",
                age_hours=item.get("age_hours") if item.get("age_hours") is not None else "—",
                conclusion=item.get("conclusion") or item.get("error_type") or "—",
            )
        )
    lines.extend(["", "> Scheduled activity is not equivalent to continuous 24/7 service."])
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
    # Monitoring is informational: API or stale-run findings are surfaced as
    # degraded telemetry without masking the repository's compile/test checks.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
