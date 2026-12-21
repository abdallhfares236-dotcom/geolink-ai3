import json

from scripts.diagnose_institution import collect_snapshot


class Queue:
    def list_jobs(self, limit):
        assert limit == 500
        return [
            {"status": "failed"},
            {"status": "queued"},
            {"status": "running", "lease_until": 90},
            {"status": "running", "lease_until": 120},
        ]


class Response:
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self):
        return json.dumps({"workflow_runs": [
            {"status": "completed", "conclusion": "failure"},
            {"status": "completed", "conclusion": "success"},
            {"status": "in_progress", "conclusion": None},
        ]}).encode()


def test_collect_snapshot_counts_failed_runs_and_expired_leases(monkeypatch):
    import scripts.diagnose_institution as diagnostics
    monkeypatch.setattr(diagnostics, "urlopen", lambda request, timeout: Response())
    snapshot = collect_snapshot(repository="owner/repo", token="test-token", queue=Queue(), now=100)
    assert snapshot["failed_workflows"] == 1
    assert snapshot["workflow_runs_observed"] == 3
    assert snapshot["failed_queue_tasks"] == 1
    assert snapshot["queued_tasks"] == 1
    assert snapshot["running_tasks"] == 2
    assert snapshot["expired_leases"] == 1
