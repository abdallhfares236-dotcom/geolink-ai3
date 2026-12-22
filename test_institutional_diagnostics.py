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
        # Prepare the complete production queue schema in this isolated CI database.
        # The collector itself receives only an Engine and must perform read-only SQL.
        from postgres_task_queue import PostgreSQLTaskQueue
        PostgreSQLTaskQueue(database_url, engine=engine)
        from sqlalchemy import text
        with engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_worker_presence (
                    instance_id VARCHAR(36) PRIMARY KEY,
                    worker_id VARCHAR(120) NOT NULL,
                    hostname VARCHAR(255) NOT NULL,
                    role VARCHAR(80) NOT NULL,
                    model_provider VARCHAR(64) NOT NULL,
                    task_types_json TEXT NOT NULL,
                    capabilities_json TEXT NOT NULL,
                    status VARCHAR(16) NOT NULL CHECK (status IN ('online','offline')),
                    started_at DOUBLE PRECISION NOT NULL,
                    last_seen_at DOUBLE PRECISION NOT NULL,
                    lease_expires_at DOUBLE PRECISION NOT NULL
                )
            """))
        snapshot = collect_snapshot(repository="", token="", queue=engine)
        assert isinstance(snapshot.get("queue_jobs_observed"), int)
        assert isinstance(snapshot.get("worker_instances_observed"), int)
        assert isinstance(snapshot.get("workers_online"), int)
        assert isinstance(snapshot.get("expired_worker_leases"), int)
        assert "queue_telemetry_error" not in snapshot
        assert "workers_telemetry_error" not in snapshot
    finally:
        engine.dispose()
