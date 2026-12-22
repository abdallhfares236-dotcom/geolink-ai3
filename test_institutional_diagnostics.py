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
    def read(self, size):
        assert size == 1_000_001
        return json.dumps({"workflow_runs": [
            {"status": "completed", "conclusion": "failure"},
            {"status": "completed", "conclusion": "success"},
            {"status": "in_progress", "conclusion": None},
        ]}).encode()


def test_collect_snapshot_counts_failed_runs_and_expired_leases(monkeypatch):
    import scripts.diagnose_institution as diagnostics
    class Opener:
        def open(self, request, timeout):
            assert timeout == 12
            assert request.get_header("Authorization") == "Bearer test-token"
            return Response()
    monkeypatch.setattr(diagnostics, "build_opener", lambda handler: Opener())
    snapshot = collect_snapshot(repository="owner/repo", token="test-token", queue=Queue(), now=100)
    assert snapshot["failed_workflows"] == 1
    assert snapshot["workflow_runs_observed"] == 3
    assert snapshot["failed_queue_tasks"] == 1
    assert snapshot["queued_tasks"] == 1
    assert snapshot["running_tasks"] == 2
    assert snapshot["expired_leases"] == 1



def test_diagnostics_redirect_handler_rejects_cross_host_redirects():
    from urllib.request import Request
    import scripts.diagnose_institution as diagnostics

    request = Request("https://api.github.com/repos/owner/repo/actions/runs")
    handler = diagnostics._RejectRedirects()
    assert handler.redirect_request(
        request, None, 302, "Found", {}, "https://attacker.example/collect"
    ) is None


def test_diagnostics_rejects_non_https_github_api_base(monkeypatch):
    import pytest
    import scripts.diagnose_institution as diagnostics

    monkeypatch.setenv("GITHUB_API_URL", "http://api.github.com")
    monkeypatch.setattr(
        diagnostics, "build_opener",
        lambda *args, **kwargs: pytest.fail("opener must not be created for an unsafe API URL"),
    )
    snapshot = diagnostics.collect_snapshot(
        repository="owner/repo", token="test-token", queue=Queue(), now=100
    )
    assert snapshot["workflow_telemetry_error"] == "invalid_api_url"
    assert "failed_workflows" not in snapshot


def test_queue_snapshot_uses_postgres_aggregate_select_without_queue_backend_mutation(monkeypatch):
    import os
    import pytest
    from sqlalchemy import create_engine
    database_url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("PostgreSQL integration URL is not configured")
    engine = create_engine(database_url, future=True)
    try:
        # This isolated CI database may not have had a worker/planner process create
        # the queue table yet. Provision only the minimal fixture schema here; the
        # collector itself must remain read-only and must not initialize the queue.
        from sqlalchemy import text
        with engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_jobs (
                    id VARCHAR(32) PRIMARY KEY,
                    status VARCHAR(16) NOT NULL,
                    lease_until DOUBLE PRECISION
                )
            """))
        snapshot = collect_snapshot(repository="", token="", queue=engine)
        assert isinstance(snapshot.get("queue_jobs_observed"), int)
        assert snapshot["queue_jobs_observed"] == 0
        assert "queue_telemetry_error" not in snapshot
    finally:
        engine.dispose()
