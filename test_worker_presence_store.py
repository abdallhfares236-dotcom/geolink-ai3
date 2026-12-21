import json

import pytest
from sqlalchemy import create_engine

from worker_presence_store import WorkerPresenceStore


def test_presence_store_persists_logical_workers_and_marks_stale_rows(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'presence.sqlite3'}", future=True)
    store = WorkerPresenceStore(engine)
    workers = [{
        "worker_id": "research_worker",
        "name": "Research specialist",
        "role": "researcher",
        "model_provider": "mock",
        "task_types": ["ai.task.research"],
        "capabilities": ["web-research", "source-validation"],
    }]

    assert store.record_snapshot(
        workers, runtime_worker_id="runtime-host-a", runtime_status="running",
        stats={"jobs_completed": 2, "last_error_type": None, "secret_payload": {"x": "y"}},
        now=100.0,
    ) == 1
    rows = store.list_workers(now=120.0, stale_after_seconds=30)
    assert len(rows) == 1
    assert rows[0]["worker_id"] == "research_worker"
    assert rows[0]["runtime_worker_id"] == "runtime-host-a"
    assert rows[0]["runtime_status"] == "running"
    assert rows[0]["stale"] is False
    assert rows[0]["task_types"] == ["ai.task.research"]
    assert rows[0]["stats"] == {"jobs_completed": 2, "last_error_type": None}
    assert "secret_payload" not in json.dumps(rows[0])

    store.record_snapshot(
        workers, runtime_worker_id="runtime-host-a", runtime_status="stopped",
        stats={"jobs_completed": 3}, now=200.0,
    )
    updated = store.list_workers(now=260.0, stale_after_seconds=45)
    assert len(updated) == 1
    assert updated[0]["runtime_status"] == "stopped"
    assert updated[0]["stats"]["jobs_completed"] == 3
    assert updated[0]["stale"] is True
    engine.dispose()


def test_presence_store_rejects_duplicate_or_malformed_worker_records(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'invalid-presence.sqlite3'}", future=True)
    store = WorkerPresenceStore(engine)
    worker = {
        "worker_id": "research_worker", "name": "Research", "role": "researcher",
        "model_provider": "mock", "task_types": ["ai.task.research"], "capabilities": [],
    }
    with pytest.raises(ValueError, match="duplicate worker_id"):
        store.record_snapshot([worker, worker], runtime_worker_id="runtime-a",
                              runtime_status="running", now=100)
    with pytest.raises(ValueError, match="invalid runtime_status"):
        store.record_snapshot([worker], runtime_worker_id="runtime-a",
                              runtime_status="unknown", now=100)
    engine.dispose()
