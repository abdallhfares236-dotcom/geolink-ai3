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
        snapshot = collect_snapshot(repository="", token="", queue=engine)
        assert isinstance(snapshot.get("queue_jobs_observed"), int)
        assert "queue_telemetry_error" not in snapshot
    finally:
        engine.dispose()



def test_postgres_snapshot_includes_durable_worker_presence_counts():
    from scripts.diagnose_institution import _collect_postgres_queue_snapshot

    class Result:
        def __init__(self, value=None, row=None):
            self.value = value
            self.row = row
        def scalar_one(self):
            return self.value
        def mappings(self):
            return self
        def one(self):
            return self.row

    class Connection:
        def __init__(self):
            self.statements = []
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def begin(self):
            return self
        def execute(self, statement):
            sql = str(statement)
            self.statements.append(sql)
            if "SET TRANSACTION READ ONLY" in sql or "SET LOCAL statement_timeout" in sql:
                return Result()
            if "FROM geolink_jobs" in sql:
                return Result(row={
                    "failed_queue_tasks": 1, "queued_tasks": 2,
                    "running_tasks": 1, "expired_leases": 0,
                    "queue_jobs_observed": 4,
                })
            if "to_regclass" in sql:
                return Result(value=True)
            if "FROM geolink_worker_presence" in sql:
                return Result(row={"online_workers": 0, "expired_worker_presence_leases": 1})
            raise AssertionError("unexpected SQL")
    class Engine:
        def __init__(self):
            self.connection = Connection()
        def connect(self):
            return self.connection

    engine = Engine()
    snapshot = _collect_postgres_queue_snapshot(engine)
    assert snapshot["worker_presence_observed"] is True
    assert snapshot["online_workers"] == 0
    assert snapshot["expired_worker_presence_leases"] == 1
    assert any("SET TRANSACTION READ ONLY" in sql for sql in engine.connection.statements)
    assert not any(any(word in sql.upper() for word in ("INSERT ", "UPDATE ", "DELETE ", "CREATE ", "ALTER "))
                   for sql in engine.connection.statements)


def test_postgres_snapshot_marks_missing_worker_presence_as_unobserved():
    from scripts.diagnose_institution import _collect_postgres_queue_snapshot

    class Result:
        def __init__(self, value=None, row=None):
            self.value = value
            self.row = row
        def scalar_one(self):
            return self.value
        def mappings(self):
            return self
        def one(self):
            return self.row

    class Connection:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def begin(self):
            return self
        def execute(self, statement):
            sql = str(statement)
            if "SET TRANSACTION READ ONLY" in sql or "SET LOCAL statement_timeout" in sql:
                return Result()
            if "FROM geolink_jobs" in sql:
                return Result(row={
                    "failed_queue_tasks": 0, "queued_tasks": 0,
                    "running_tasks": 0, "expired_leases": 0,
                    "queue_jobs_observed": 0,
                })
            if "to_regclass" in sql:
                return Result(value=False)
            raise AssertionError("presence table must not be queried when absent")
    class Engine:
        def connect(self):
            return Connection()

    snapshot = _collect_postgres_queue_snapshot(Engine())
    assert snapshot["worker_presence_observed"] is False
    assert "online_workers" not in snapshot


def test_runtime_diagnostics_escalate_queued_work_without_live_workers():
    from agent_capability_framework import diagnose_runtime

    findings = diagnose_runtime({
        "failed_workflows": 0,
        "idle_worker_cycles": 0,
        "expired_leases": 0,
        "blocked_tasks": 0,
        "failed_queue_tasks": 0,
        "queued_tasks": 3,
        "worker_presence_observed": True,
        "online_workers": 0,
        "expired_worker_presence_leases": 0,
    })
    finding = next(item for item in findings if item["code"] == "workers.idle")
    assert finding["severity"] == "high"
    assert "no worker has a live presence lease" in finding["cause"]


def test_runtime_diagnostics_report_expired_worker_presence_lease():
    from agent_capability_framework import diagnose_runtime

    findings = diagnose_runtime({
        "failed_workflows": 0,
        "idle_worker_cycles": 0,
        "expired_leases": 0,
        "blocked_tasks": 0,
        "failed_queue_tasks": 0,
        "worker_presence_observed": True,
        "online_workers": 1,
        "expired_worker_presence_leases": 2,
    })
    finding = next(item for item in findings if item["code"] == "queue.expired_leases")
    assert finding["severity"] == "high"
    assert "worker-presence lease" in finding["cause"]
