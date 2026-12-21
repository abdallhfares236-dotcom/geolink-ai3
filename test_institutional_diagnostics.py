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


def test_collect_snapshot_includes_worker_runtime_and_handler_liveness(tmp_path):
    from sqlalchemy import create_engine
    from worker_presence_store import WorkerPresenceStore

    class QueueWithEngine(Queue):
        pass

    engine = create_engine(f"sqlite:///{tmp_path / 'diagnostic-presence.sqlite3'}", future=True)
    queue = QueueWithEngine()
    queue.engine = engine
    presence = WorkerPresenceStore(engine)
    presence.record_snapshot([
        {"worker_id": "research_worker", "name": "Research", "role": "researcher",
         "model_provider": "mock", "task_types": ["ai.task.research"],
         "capabilities": ["evidence-research"]},
        {"worker_id": "coding_worker", "name": "Coding", "role": "coder",
         "model_provider": "mock", "task_types": ["ai.task.coding"],
         "capabilities": ["implementation"]},
    ], runtime_worker_id="runtime-host-1", runtime_status="running",
       stats={"jobs_completed": 4}, now=90)

    snapshot = collect_snapshot(repository="", token="", queue=queue, now=100)
    assert snapshot["worker_presence_observed"] is True
    assert snapshot["worker_handlers_registered"] == 2
    assert snapshot["worker_handlers_online"] == 2
    assert snapshot["worker_handlers_stale"] == 0
    # Two logical specialist handlers share one runtime process in this deployment.
    assert snapshot["worker_runtime_processes_online"] == 1
    engine.dispose()


def test_collect_snapshot_reports_missing_presence_table_without_creating_it(tmp_path):
    from sqlalchemy import create_engine, inspect

    class QueueWithEngine(Queue):
        pass

    engine = create_engine(f"sqlite:///{tmp_path / 'diagnostic-no-presence.sqlite3'}", future=True)
    queue = QueueWithEngine()
    queue.engine = engine
    snapshot = collect_snapshot(repository="", token="", queue=queue, now=100)
    assert snapshot["worker_presence_observed"] is False
    assert snapshot["worker_presence_error"] == "OperationalError"
    assert "geolink_worker_presence" not in inspect(engine).get_table_names()
    engine.dispose()
