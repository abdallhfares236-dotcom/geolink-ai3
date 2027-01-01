from pathlib import Path


def test_postgres_cloud_acceptance_verifies_durable_worker_results_and_released_leases():
    workflow = Path(
        ".github/workflows/postgres-cloud-e2e-worker-loop.yml"
    ).read_text(encoding="utf-8")

    assert "Exercise real PostgreSQL queue idempotency, leases, fencing, and recovery" in workflow
    assert "GEOLINK_TEST_POSTGRES_URL" in workflow
    assert "python -m pytest -q test_postgres_task_queue.py" in workflow
    assert "Verify every PostgreSQL worker task has a durable fenced result" in workflow
    assert "queue.get_by_task_id(task_id)" in workflow
    assert 'task.get("status") != "completed"' in workflow
    assert 'not isinstance(task.get("result"), dict) or not task["result"]' in workflow
    assert 'task.get("lease_owner") is not None' in workflow
    assert 'task.get("lease_until") is not None' in workflow
    assert "worker-task-evidence.json" in workflow
    assert "result_persisted" in workflow
    assert "lease_released" in workflow
    assert "Preserve bounded worker execution evidence" in workflow
    assert "actions/upload-artifact@v7.0.2" in workflow
    assert "retention-days: 14" in workflow
