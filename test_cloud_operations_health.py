"""Tests for read-only scheduled cloud workflow observability."""
import json
from datetime import datetime, timezone

from scripts.cloud_operations_health import inspect_scheduled_workflows, render_markdown


class Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


def test_scheduled_workflow_health_reports_recent_and_stale_runs():
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        index = len(calls) - 1
        hours_ago = (1, 5, 15)[index]
        from datetime import timedelta
        created = (now - timedelta(hours=hours_ago)).isoformat()
        return Response({"workflow_runs": [{
            "created_at": created, "conclusion": "success",
            "html_url": "https://github.com/example/run",
        }]})

    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now, opener=opener,
    )
    assert report["status"] == "degraded"
    assert [item["status"] for item in report["components"]] == [
        "observed_recently", "stale", "stale",
    ]
    assert len(calls) == 3
    markdown = render_markdown(report)
    assert "not equivalent to continuous 24/7 service" in markdown


def test_missing_schedule_runs_are_reported_not_claimed_healthy():
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    report = inspect_scheduled_workflows(
        "owner/repo", "test-token", now=now,
        opener=lambda request, timeout: Response({"workflow_runs": []}),
    )
    assert report["status"] == "degraded"
    assert all(item["status"] == "never_observed" for item in report["components"])
