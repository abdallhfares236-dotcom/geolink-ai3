from institutional_continuity import InstitutionalContinuity
from geolink_orchestrator import GeoLinkOrchestrator
import pytest


def _orchestrator_with_store(tmp_path):
    orchestrator = GeoLinkOrchestrator.__new__(GeoLinkOrchestrator)
    orchestrator.continuity = InstitutionalContinuity(
        str(tmp_path / "institutional-continuity.sqlite3")
    )
    return orchestrator


def test_orchestrator_exposes_institutional_handoff(tmp_path):
    orchestrator = _orchestrator_with_store(tmp_path)

    briefing = orchestrator.get_continuity_briefing()

    assert "# GeoLink Institutional Handoff" in briefing
    assert "GeoLink independent AI organization" in briefing
    assert "does not authorize repository writes" in briefing


def test_orchestrator_records_planned_progress(tmp_path):
    orchestrator = _orchestrator_with_store(tmp_path)

    result = orchestrator.record_continuity_event(
        "progress",
        "Integrate session continuity",
        "The orchestrator can now load the institutional briefing.",
        status="planned",
    )

    assert result["ok"] is True
    briefing = orchestrator.get_continuity_briefing()
    assert "Integrate session continuity" in briefing
    assert "| progress | planned]" in briefing


def test_orchestrator_cannot_mark_progress_verified_without_evidence(tmp_path):
    orchestrator = _orchestrator_with_store(tmp_path)

    with pytest.raises(ValueError, match="HTTPS evidence URL"):
        orchestrator.record_continuity_event(
            "verification",
            "Claim CI passed",
            "This claim has no attached evidence.",
            status="verified",
        )


def test_orchestrator_exposes_only_safe_task_queue_metadata(tmp_path):
    class FakeQueue:
        def list_jobs(self, limit=100):
            return [{
                "id": "job-123",
                "task_type": "research",
                "status": "completed",
                "attempts": 2,
                "max_attempts": 3,
                "available_at": 100.0,
                "lease_until": None,
                "created_at": 90.0,
                "updated_at": 110.0,
                "payload": {"prompt": "private user content"},
                "result": {"answer": "private result"},
                "lease_owner": "worker-secret-name",
                "last_error": "sensitive internal detail",
            }]

    orchestrator = _orchestrator_with_store(tmp_path)
    orchestrator.task_queue = FakeQueue()

    snapshot = orchestrator.get_task_queue_snapshot()

    assert snapshot == [{
        "id": "job-123",
        "task_type": "research",
        "status": "completed",
        "attempts": 2,
        "max_attempts": 3,
        "available_at": 100.0,
        "lease_until": None,
        "created_at": 90.0,
        "updated_at": 110.0,
    }]
    assert "payload" not in snapshot[0]
    assert "result" not in snapshot[0]
    assert "lease_owner" not in snapshot[0]


def test_orchestrator_queue_snapshot_is_empty_without_queue(tmp_path):
    orchestrator = _orchestrator_with_store(tmp_path)

    assert orchestrator.get_task_queue_snapshot() == []


def test_orchestrator_snapshot_reads_real_queue_without_payload_or_result(tmp_path):
    from task_queue import SQLiteTaskQueue

    queue = SQLiteTaskQueue(str(tmp_path / "jobs.sqlite3"))
    queued = queue.enqueue(
        "research",
        {"prompt": "private task payload"},
        idempotency_key="continuity-test-job",
    )
    orchestrator = _orchestrator_with_store(tmp_path)
    orchestrator.task_queue = queue

    snapshot = orchestrator.get_task_queue_snapshot(limit=10)

    assert len(snapshot) == 1
    assert snapshot[0]["id"] == queued["job"]["id"]
    assert snapshot[0]["task_type"] == "research"
    assert snapshot[0]["status"] == "queued"
    assert "payload" not in snapshot[0]
    assert "result" not in snapshot[0]
    assert "idempotency_key" not in snapshot[0]


def test_orchestrator_records_ci_as_verified_only_for_matching_success(tmp_path):
    orchestrator = _orchestrator_with_store(tmp_path)
    commit = "a" * 40
    run = {
        "id": 456,
        "status": "completed",
        "conclusion": "success",
        "head_sha": commit,
        "html_url": "https://github.com/abdallhfares236-dotcom/geolink-ai3/actions/runs/456",
        "repository": {"full_name": "abdallhfares236-dotcom/geolink-ai3"},
    }

    result = orchestrator.record_github_actions_verification(
        run,
        expected_repository="abdallhfares236-dotcom/geolink-ai3",
        expected_commit_sha=commit,
    )

    assert result["verified"] is True
    event = orchestrator.continuity.list_events(limit=1)[0]
    assert event["status"] == "verified"
    assert event["evidence"] == run["html_url"]
    assert event["evidence_type"] == "github_actions_run"
    assert event["source_ref"] == f"abdallhfares236-dotcom/geolink-ai3@{commit}"
    assert event["verified_at"]


def test_orchestrator_records_mismatched_ci_as_blocked(tmp_path):
    orchestrator = _orchestrator_with_store(tmp_path)
    commit = "a" * 40
    run = {
        "id": 457,
        "status": "completed",
        "conclusion": "failure",
        "head_sha": commit,
        "html_url": "https://github.com/abdallhfares236-dotcom/geolink-ai3/actions/runs/457",
        "repository": {"full_name": "abdallhfares236-dotcom/geolink-ai3"},
    }

    result = orchestrator.record_github_actions_verification(
        run,
        expected_repository="abdallhfares236-dotcom/geolink-ai3",
        expected_commit_sha=commit,
    )

    assert result["verified"] is False
    event = orchestrator.continuity.list_events(limit=1)[0]
    assert event["status"] == "blocked"
    assert "run_not_successful" in event["detail"]
    assert event["evidence"] is None
