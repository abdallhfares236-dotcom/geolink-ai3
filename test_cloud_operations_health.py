"""Tests for read-only scheduled cloud workflow observability."""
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


def test_scheduled_workflow_health_checks_execution_not_only_run_presence():
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        index = (len(calls) - 1) // 2
        if "/workflows/" in request.full_url:
            created = (now - timedelta(hours=(0.1, 0.1, 7)[index])).isoformat()
            return Response({"workflow_runs": [{
                "id": 100 + index, "created_at": created,
                "conclusion": "success", "html_url": "https://github.com/example/run",
            }]})
        if index == 1:
            # The worker ran on schedule but correctly skipped execution because
            # there was no approved task. This must not be reported as active work.
            return Response({"jobs": [{"steps": [
                {"name": "Confirm idle worker session",
                 "conclusion": "success", "status": "completed"},
                {"name": "Process only task-approved free-model work",
                 "conclusion": "skipped", "status": "completed"},
            ]}]})
        return Response({"jobs": [{"steps": [
            {"name": ("Process one bounded planner cycle" if index == 0
                      else "Run bounded executive supervision"),
             "conclusion": "success", "status": "completed"},
        ]}]})

    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now, opener=opener,
        allow_workflow_call=True,
    )
    assert report["status"] == "healthy"
    assert [item["status"] for item in report["components"]] == [
        "healthy", "healthy", "healthy",
    ]
    assert [item["execution_state"] for item in report["components"]] == [
        "executed", "idle_no_approved_work", "executed",
    ]
    assert len(calls) == 6
    markdown = render_markdown(report)
    assert "not proof of a resident 24/7 daemon" in markdown


def test_five_minute_services_degrade_after_three_missed_intervals():
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    calls = []

    def opener(request, timeout):
        index = (len(calls)) // 2
        calls.append(request.full_url)
        if "/workflows/" in request.full_url:
            age_hours = (16 / 60, 16 / 60, 7)[index]
            return Response({"workflow_runs": [{
                "id": 200 + index,
                "created_at": (now - timedelta(hours=age_hours)).isoformat(),
                "conclusion": "success",
            }]})
        step_name = (
            "Process one bounded planner cycle" if index == 0 else
            "Process only task-approved free-model work" if index == 1 else
            "Run bounded executive supervision"
        )
        if index == 1:
            return Response({"jobs": [{"steps": [
                {"name": "Confirm idle worker session", "status": "completed", "conclusion": "success"},
                {"name": step_name, "status": "completed", "conclusion": "skipped"},
            ]}]})
        return Response({"jobs": [{"steps": [
            {"name": step_name, "status": "completed", "conclusion": "success"},
        ]}]})

    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now, opener=opener,
    )

    assert [item["max_age_hours"] for item in report["components"]] == [0.25, 0.25, 8]
    assert [item["status"] for item in report["components"]] == ["stale", "stale", "healthy"]
    assert report["status"] == "degraded"


def test_skipped_supervisor_is_not_mistaken_for_successful_execution():
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)

    def opener(request, timeout):
        if "/workflows/" in request.full_url:
            return Response({"workflow_runs": [{
                "id": 1, "created_at": now.isoformat(), "conclusion": "success",
            }]})
        return Response({"jobs": [{"steps": [{
            "name": "Run bounded executive supervision",
            "status": "completed", "conclusion": "skipped",
        }]}]})

    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now, opener=opener,
    )
    assert report["components"][2]["execution_state"] == "not_executed"
    assert report["components"][2]["status"] == "not_executing"
    assert report["status"] == "degraded"


def test_missing_schedule_runs_are_reported_not_claimed_healthy():
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now,
        opener=lambda request, timeout: Response({"workflow_runs": []}),
    )
    assert report["status"] == "degraded"
    assert all(item["status"] == "never_observed" for item in report["components"])


def test_worker_preflight_failure_is_not_reported_as_idle_or_healthy():
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)

    def opener(request, timeout):
        if "/workflows/" in request.full_url:
            return Response({"workflow_runs": [{
                "id": 2, "created_at": now.isoformat(), "conclusion": "failure",
                "html_url": "https://github.com/example/failed-worker-run",
            }]})
        return Response({"jobs": [{"steps": [
            {"name": "Skip idle sessions when no approved task is ready",
             "conclusion": "success", "status": "completed"},
            {"name": "Confirm idle worker session",
             "conclusion": "skipped", "status": "completed"},
            {"name": "Verify durable worker presence schema",
             "conclusion": "failure", "status": "completed"},
            {"name": "Process only task-approved free-model work",
             "conclusion": "skipped", "status": "completed"},
        ]}]})

    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now, opener=opener,
    )
    worker = report["components"][1]
    assert worker["execution_state"] == "preflight_failed"
    assert worker["status"] == "not_executing"
    assert report["status"] == "degraded"



def test_cloud_pulse_exits_nonzero_when_scheduled_operations_are_degraded(monkeypatch, tmp_path):
    summary = tmp_path / "summary.md"
    report = {
        "status": "degraded",
        "checked_at": "2027-01-01T00:00:00+00:00",
        "scope": "scheduled GitHub Actions execution",
        "components": [{
            "component": "executive_supervisor",
            "workflow": "executive-supervisor.yml",
            "status": "not_executing",
            "execution_state": "preflight_failed",
            "last_run_at": None,
            "age_hours": None,
            "conclusion": "failure",
        }],
    }
    monkeypatch.setattr(health_module, "inspect_scheduled_workflows", lambda *args, **kwargs: report)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    assert health_module.main() == 1
    assert "degraded" in summary.read_text(encoding="utf-8")


def test_reusable_workflow_call_runs_count_only_when_called_from_main():
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    run_meta = {
        "cloud-planner-session.yml": (801, "workflow_call"),
        "free-model-cloud-worker.yml": (802, "schedule"),
        "executive-supervisor.yml": (803, "schedule"),
    }

    def opener(request, timeout):
        if "/workflows/" in request.full_url:
            filename = next(name for name in run_meta if name in request.full_url)
            run_id, event = run_meta[filename]
            return Response({"workflow_runs": [
                {
                    "id": run_id + 100,
                    "event": "workflow_dispatch",
                    "head_branch": "main",
                    "created_at": now.isoformat(),
                    "conclusion": "success",
                },
                {
                    "id": run_id,
                    "event": event,
                    "head_branch": "main",
                    "created_at": (now - timedelta(minutes=2)).isoformat(),
                    "conclusion": "success",
                },
                {
                    "id": run_id + 200,
                    "event": "workflow_call",
                    "head_branch": "feature/untrusted",
                    "created_at": now.isoformat(),
                    "conclusion": "success",
                },
            ]})
        if "/runs/802/jobs" in request.full_url:
            return Response({"jobs": [{"steps": [
                {"name": "Confirm idle worker session",
                 "conclusion": "success", "status": "completed"},
                {"name": "Process only task-approved free-model work",
                 "conclusion": "skipped", "status": "completed"},
            ]}]})
        if "/runs/803/jobs" in request.full_url:
            return Response({"jobs": [{"steps": [
                {"name": "Run bounded executive supervision",
                 "conclusion": "success", "status": "completed"},
            ]}]})
        return Response({"jobs": [{"steps": [
            {"name": "Process one bounded planner cycle",
             "conclusion": "success", "status": "completed"},
        ]}]})

    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now, opener=opener,
        allow_workflow_call=True,
    )
    assert report["status"] == "healthy", report["components"]
    assert report["components"][0]["source_event"] == "workflow_call"
    assert report["components"][1]["source_event"] == "schedule"
    assert report["components"][2]["source_event"] == "schedule"


def test_workflow_call_runs_are_not_mistaken_for_scheduled_runs_after_manual_or_push_dispatch():
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)

    def opener(request, timeout):
        if "/workflows/" in request.full_url:
            return Response({"workflow_runs": [{
                "id": 910,
                "event": "workflow_call",
                "head_branch": "main",
                "created_at": (now - timedelta(minutes=1)).isoformat(),
                "conclusion": "success",
            }]})
        return Response({"jobs": [{"steps": [{
            "name": "Process one bounded planner cycle",
            "conclusion": "success",
            "status": "completed",
        }]}]})

    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now, opener=opener,
        allow_workflow_call=False,
    )
    assert report["components"][0]["status"] == "never_observed"
