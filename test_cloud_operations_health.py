"""Tests for schedule-aware reusable workflow observability."""
import json
from datetime import datetime, timezone, timedelta

from scripts.cloud_operations_health import inspect_scheduled_workflows, render_markdown
import scripts.cloud_operations_health as health_module


class Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


def _fixture_opener(now, *, parent_event="schedule", child_offset_seconds=60,
                    worker_idle=True, include_children=True):
    parent_id = 900
    ids = {
        "cloud-planner-session.yml": 901,
        "free-model-cloud-worker.yml": 902,
        "executive-supervisor.yml": 903,
    }
    def opener(request, timeout):
        url = request.full_url
        if f"/workflows/cloud-control-plane-scheduler.yml/runs?" in url:
            runs = []
            if parent_event:
                runs.append({
                    "id": parent_id, "event": parent_event, "head_branch": "main",
                    "created_at": now.isoformat(), "conclusion": "success",
                    "html_url": "https://github.com/example/scheduler",
                })
            # Manual/push runs must never become schedule evidence.
            runs.append({
                "id": 899, "event": "workflow_dispatch", "head_branch": "main",
                "created_at": now.isoformat(), "conclusion": "success",
            })
            return Response({"workflow_runs": runs})
        if f"/runs/{parent_id}/jobs?" in url:
            return Response({"jobs": [
                {"name": "Run one bounded planner session", "conclusion": "success"},
                {"name": "Run one bounded task-approved worker session", "conclusion": "success"},
            ]})
        if "/workflows/" in url:
            filename = next(name for name in ids if name in url)
            event = "workflow_call" if "event=workflow_call" in url else "schedule"
            runs = []
            if event == "workflow_call" and include_children and parent_event == "schedule":
                runs.append({
                    "id": ids[filename], "event": "workflow_call", "head_branch": "main",
                    "created_at": (now - timedelta(seconds=child_offset_seconds)).isoformat(),
                    "conclusion": "success", "html_url": "https://github.com/example/child",
                })
                # Same event from an untrusted feature branch is ignored.
                runs.append({
                    "id": ids[filename] + 10, "event": "workflow_call",
                    "head_branch": "feature/untrusted", "created_at": now.isoformat(),
                    "conclusion": "success",
                })
            return Response({"workflow_runs": runs})
        for filename, run_id in ids.items():
            if f"/runs/{run_id}/jobs?" in url:
                if filename == "cloud-planner-session.yml":
                    step = {"name": "Process one bounded planner cycle",
                            "status": "completed", "conclusion": "success"}
                elif filename == "free-model-cloud-worker.yml":
                    if worker_idle:
                        steps = [
                            {"name": "Confirm idle worker session", "status": "completed", "conclusion": "success"},
                            {"name": "Process only task-approved free-model work", "status": "completed", "conclusion": "skipped"},
                        ]
                    else:
                        steps = [
                            {"name": "Confirm idle worker session", "status": "completed", "conclusion": "skipped"},
                            {"name": "Process only task-approved free-model work", "status": "completed", "conclusion": "success"},
                        ]
                    return Response({"jobs": [{"steps": steps}]})
                else:
                    step = {"name": "Run bounded executive supervision",
                            "status": "completed", "conclusion": "success"}
                return Response({"jobs": [{"steps": [step]}]})
        raise AssertionError(f"Unexpected API request: {url}")
    return opener


def test_central_scheduled_parent_and_reusable_children_are_healthy():
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now,
        opener=_fixture_opener(now),
    )
    assert report["status"] == "healthy"
    assert [item["component"] for item in report["components"]] == [
        "central_scheduler", "planner", "worker", "executive_supervisor",
    ]
    assert [item["status"] for item in report["components"]] == [
        "healthy", "healthy", "healthy", "never_observed",
    ] if False else [
        "healthy", "healthy", "healthy", "never_observed",
    ]
    assert report["components"][1]["source_event"] == "workflow_call"
    assert report["components"][1]["parent_scheduler_run_id"] == 900
    assert report["components"][2]["execution_state"] == "idle_no_approved_work"
    assert "not proof of a resident 24/7 daemon" in render_markdown(report)


def test_manual_or_push_parent_never_counts_as_recurring_schedule():
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now,
        opener=_fixture_opener(now, parent_event="workflow_dispatch"),
    )
    assert report["components"][0]["status"] == "never_observed"
    assert report["components"][1]["status"] == "never_observed"
    assert report["status"] == "degraded"


def test_reusable_children_outside_parent_window_do_not_count():
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now,
        opener=_fixture_opener(now, child_offset_seconds=900),
    )
    assert report["components"][1]["status"] == "never_observed"
    assert report["components"][2]["status"] == "never_observed"
    assert report["status"] == "degraded"


def test_failed_central_scheduler_job_degrades_even_when_parent_run_is_recent():
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    opener = _fixture_opener(now)
    def failing(request, timeout):
        response = opener(request, timeout)
        if f"/runs/900/jobs?" in request.full_url:
            return Response({"jobs": [
                {"name": "Run one bounded planner session", "conclusion": "failure"},
                {"name": "Run one bounded task-approved worker session", "conclusion": "success"},
            ]})
        return response
    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now, opener=failing,
    )
    assert report["components"][0]["status"] == "not_executing"
    assert report["status"] == "degraded"


def test_five_minute_services_degrade_after_three_missed_intervals():
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now - timedelta(minutes=16),
        opener=_fixture_opener(now),
    )
    assert report["components"][0]["status"] == "stale"
    assert report["status"] == "degraded"


def test_cloud_pulse_exits_nonzero_when_scheduled_operations_are_degraded(monkeypatch, tmp_path):
    summary = tmp_path / "summary.md"
    report = {
        "status": "degraded", "checked_at": "2027-01-01T00:00:00+00:00",
        "scope": "scheduled GitHub Actions execution",
        "components": [{
            "component": "central_scheduler", "workflow": "cloud-control-plane-scheduler.yml",
            "status": "not_executing", "execution_state": "not_executed",
            "last_run_at": None, "age_hours": None, "conclusion": "failure",
        }],
    }
    monkeypatch.setattr(health_module, "inspect_scheduled_workflows", lambda *args: report)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert health_module.main() == 1
    assert "degraded" in summary.read_text(encoding="utf-8")
