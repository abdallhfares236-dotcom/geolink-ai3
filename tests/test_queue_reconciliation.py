from geolink_orchestrator import GeoLinkOrchestrator


class FakeQueue:
    def __init__(self, jobs):
        self.jobs = jobs

    def list_jobs(self, limit=100):
        return self.jobs[:limit]


def _orchestrator(jobs):
    orchestrator = GeoLinkOrchestrator.__new__(GeoLinkOrchestrator)
    orchestrator.task_queue = FakeQueue(jobs)
    return orchestrator


def test_queue_reconciliation_counts_states_and_detects_expired_lease():
    orchestrator = _orchestrator([
        {"id": "q1", "status": "queued", "lease_until": None},
        {"id": "r1", "status": "running", "lease_until": 99.0},
        {"id": "c1", "status": "completed", "lease_until": None},
        {"id": "f1", "status": "failed", "lease_until": None},
    ])

    report = orchestrator.get_task_queue_reconciliation(now=100.0)

    assert report["read_only"] is True
    assert report["job_count"] == 4
    assert report["status_counts"] == {
        "completed": 1, "failed": 1, "queued": 1, "running": 1,
    }
    assert report["anomalies"] == [{"type": "stale_lease", "job_id": "r1"}]


def test_queue_reconciliation_flags_missing_ids_unknown_states_and_bad_leases():
    orchestrator = _orchestrator([
        {"status": "running", "lease_until": None},
        {"id": "x1", "status": "mystery", "lease_until": None},
        {"id": "x-unhashable", "status": {"unexpected": "object"}, "lease_until": None},
        {"id": "r2", "status": "running", "lease_until": "later"},
        {"id": "q2", "status": "queued", "lease_until": 200.0},
    ])

    report = orchestrator.get_task_queue_reconciliation(now=100.0)

    assert report["anomaly_count"] == 6
    assert {item["type"] for item in report["anomalies"]} == {
        "missing_job_id",
        "unknown_status",
        "running_without_valid_lease",
        "unexpected_lease_metadata",
    }


def test_queue_reconciliation_does_not_expose_payload_or_mutate_jobs():
    jobs = [{
        "id": "q3",
        "status": "queued",
        "lease_until": None,
        "payload": {"prompt": "private"},
        "result": {"secret": "private"},
    }]
    orchestrator = _orchestrator(jobs)

    report = orchestrator.get_task_queue_reconciliation(now=100.0)

    assert report["anomaly_count"] == 0
    assert "payload" not in report
    assert "result" not in report
    assert jobs[0]["status"] == "queued"


def test_queue_reconciliation_without_queue_returns_empty_report():
    orchestrator = GeoLinkOrchestrator.__new__(GeoLinkOrchestrator)
    orchestrator.task_queue = None

    report = orchestrator.get_task_queue_reconciliation(now=100.0)

    assert report["job_count"] == 0
    assert report["anomaly_count"] == 0


def test_real_sqlite_queue_reconciliation_is_read_only(tmp_path):
    from task_queue import SQLiteTaskQueue

    queue = SQLiteTaskQueue(str(tmp_path / "jobs.sqlite3"))
    queued = queue.enqueue(
        "integration-check",
        {"safe": "payload"},
        idempotency_key="reconciliation-read-only-check",
    )
    job_id = queued["job"]["id"]
    claimed = queue.claim_next("worker-a", lease_seconds=60)
    assert claimed["id"] == job_id

    # Simulate an expired lease using test-only SQL; reconciliation itself must not write.
    with queue._connect() as conn:
        conn.execute(
            "UPDATE geolink_jobs SET lease_until = ? WHERE id = ?",
            (99.0, job_id),
        )

    before = queue.get(job_id)
    orchestrator = GeoLinkOrchestrator.__new__(GeoLinkOrchestrator)
    orchestrator.task_queue = queue

    report = orchestrator.get_task_queue_reconciliation(now=100.0)
    after = queue.get(job_id)

    assert report["read_only"] is True
    assert report["anomalies"] == [{"type": "stale_lease", "job_id": job_id}]
    assert "payload" not in report
    assert "result" not in report
    for field in (
        "status", "attempts", "lease_owner", "lease_until",
        "payload", "result", "last_error", "available_at",
    ):
        assert after[field] == before[field]
