"""Tests for central-scheduler-aware reusable workflow observability."""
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


def _fixture_opener(parent_time, *, parent_event="schedule", child_offset_seconds=60,
                    worker_idle=True, include_children=True):
    ids = {
        "cloud-planner-session.yml": 901,
        "free-model-cloud-worker.yml": 902,
        "executive-supervisor.yml": 903,
    }

    def opener(request, timeout):
        url = request.full_url
        if "/workflows/cloud-control-plane-scheduler.yml/runs?" in url:
            runs = []
            if parent_event:
                runs.append({
                    "id": 900, "event": parent_event, "head_branch": "main",
                    "created_at": parent_time.isoformat(), "conclusion": "success",
                    "html_url": "https://github.com/example/scheduler",
                })
            runs.append({
                "id": 899, "event": "workflow_dispatch", "head_branch": "main",
                "created_at": parent_time.isoformat(), "conclusion": "success",
            })
            return Response({"workflow_runs": runs})
        if "/runs/900/jobs?" in url:
            return Response({"jobs": [
                {"name": "Run one bounded planner session", "conclusion": "success"},
                {"name": "Run one bounded task-approved worker session", "conclusion": "success"},
            ]})
        if "/workflows/" in url:
            filename = next(name for name in ids if name in url)
            event = "workflow_call" if "event=workflow_call" in url else "schedule"
            runs = []
            if event == "schedule" and filename == "executive-supervisor.yml":
                runs.append({
                    "id": ids[filename], "event": "schedule", "head_branch": "main",
                    "created_at": parent_time.isoformat(), "conclusion": "success",
                    "html_url": "https://github.com/example/executive",
                })
            if event == "workflow_call" and include_children and parent_event == "schedule":
                runs.append({
                    "id": ids[filename], "event": "workflow_call", "head_branch": "main",
                    "created_at": (parent_time - timedelta(seconds=child_offset_seconds)).isoformat(),
                    "conclusion": "success", "html_url": "https://github.com/example/child",
                })
                runs.append({
                    "id": ids[filename] + 10, "event": "workflow_call",
                    "head_branch": "feature/untrusted", "created_at": parent_time.isoformat(),
                    "conclusion": "success",
                })
            return Response({"workflow_runs": runs})
        for filename, run_id in ids.items():
            if f"/runs/{run_id}/jobs?" in url:
                if filename == "cloud-planner-session.yml":
                    steps = [{"name": "Process one bounded planner cycle",
                              "status": "completed", "conclusion": "success"}]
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
                else:
                    steps = [{"name": "Run bounded executive supervision",
                              "status": "completed", "conclusion": "success"}]
                return Response({"jobs": [{"steps": steps}]})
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
        "healthy", "healthy", "healthy", "healthy",
    ]
    assert report["components"][1]["source_event"] == "workflow_call"
    assert report["components"][1]["parent_scheduler_run_id"] == 900
    assert report["components"][2]["execution_state"] == "idle_no_approved_work"
    assert "not proof of a resident 24/7 daemon" in render_markdown(report)


def test_manual_parent_does_not_count_as_recurring_schedule():
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now,
        opener=_fixture_opener(now, parent_event="workflow_dispatch"),
    )
    assert report["components"][0]["status"] == "stale"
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


def test_failed_central_scheduler_child_job_degrades_health():
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    opener = _fixture_opener(now)

    def failing(request, timeout):
        response = opener(request, timeout)
        if "/runs/900/jobs?" in request.full_url:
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


def test_central_scheduler_stale_after_three_missed_ten_minute_intervals():
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    old_run = now - timedelta(minutes=31)
    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now,
        opener=_fixture_opener(old_run),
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
