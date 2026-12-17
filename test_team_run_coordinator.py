import pytest

from agent_team_manager import AgentTeamManager, TeamDefinition, TeamPlanStep
from task_queue import SQLiteTaskQueue
from team_run_coordinator import TeamRunCoordinator, TeamRunCoordinatorError
from worker_runtime import WorkerDefinition, WorkerRegistry


def setup(tmp_path):
    queue = SQLiteTaskQueue(str(tmp_path / "coordinator.sqlite3"))
    workers = WorkerRegistry()
    workers.register(
        WorkerDefinition("planner-1", "Planner", "planner", ("plan",)),
        lambda payload, context: {"ok": True},
    )
    workers.register(
        WorkerDefinition("researcher-1", "Researcher", "researcher", ("research",)),
        lambda payload, context: {"ok": True},
    )
    workers.register(
        WorkerDefinition("reviewer-1", "Reviewer", "reviewer", ("review",)),
        lambda payload, context: {"ok": True},
    )
    manager = AgentTeamManager(workers, queue)
    manager.register_team(TeamDefinition(
        "core-team", "Core team",
        ("planner-1", "researcher-1", "reviewer-1"),
    ))
    coordinator = TeamRunCoordinator(manager)
    plan = manager.create_plan("core-team", "run-1", [
        TeamPlanStep("plan", "planner-1", "plan", {"goal": "design"}),
        TeamPlanStep("research", "researcher-1", "research", {"topic": "agents"}, ("plan",)),
        TeamPlanStep("review", "reviewer-1", "review", {"artifact": "report"}, ("research",)),
    ])
    return queue, manager, coordinator, plan


def complete_job(queue, job_id):
    job = queue.claim_next("test-worker")
    assert job["id"] == job_id
    return queue.complete(
        job_id, "test-worker", {"verified": True}, lease_token=job["lease_token"]
    )


def fail_job(queue, job_id):
    job = queue.claim_next("test-worker")
    assert job["id"] == job_id
    return queue.fail(
        job_id, "test-worker", "permanent failure",
        retryable=False, lease_token=job["lease_token"],
    )


def test_submit_schedules_only_root_and_persists_mapping(tmp_path):
    queue, _, coordinator, plan = setup(tmp_path)
    result = coordinator.submit(plan)
    assert result["status"] == "queued"
    assert [step["status"] for step in result["steps"]] == ["queued", "waiting", "waiting"]
    assert len(queue.list_jobs()) == 1

    # A fresh coordinator instance recovers the plan and its job mapping from SQLite.
    recovered = TeamRunCoordinator(coordinator.manager)
    again = recovered.refresh("core-team", "run-1")
    assert again["steps"][0]["status"] == "queued"
    assert len(queue.list_jobs()) == 1


def test_only_completed_queue_job_unlocks_dependent_step(tmp_path):
    queue, _, coordinator, plan = setup(tmp_path)
    first = coordinator.submit(plan)
    first_job = first["steps"][0]["job_id"]

    waiting = coordinator.refresh("core-team", "run-1")
    assert waiting["steps"][1]["status"] == "waiting"
    assert len(queue.list_jobs()) == 1

    complete_job(queue, first_job)
    second = coordinator.refresh("core-team", "run-1")
    assert second["steps"][0]["status"] == "completed"
    assert second["steps"][1]["status"] == "queued"
    assert second["steps"][2]["status"] == "waiting"
    assert len(queue.list_jobs()) == 2


def test_failed_step_blocks_downstream_steps(tmp_path):
    queue, _, coordinator, plan = setup(tmp_path)
    first = coordinator.submit(plan)
    fail_job(queue, first["steps"][0]["job_id"])

    result = coordinator.refresh("core-team", "run-1")
    assert result["steps"][0]["status"] == "failed"
    assert result["steps"][1]["status"] == "blocked"
    assert result["steps"][2]["status"] == "blocked"
    assert len(queue.list_jobs()) == 1


def test_same_run_id_cannot_be_reused_for_different_plan(tmp_path):
    _, manager, coordinator, plan = setup(tmp_path)
    coordinator.submit(plan)
    changed = manager.create_plan("core-team", "run-1", [
        TeamPlanStep("plan", "planner-1", "plan", {"goal": "different"}),
    ])
    with pytest.raises(TeamRunCoordinatorError, match="different plan"):
        coordinator.submit(changed)


def test_unknown_run_cannot_be_refreshed(tmp_path):
    _, _, coordinator, _ = setup(tmp_path)
    with pytest.raises(TeamRunCoordinatorError, match="not found"):
        coordinator.refresh("core-team", "missing-run")


def test_completed_run_is_reported_only_after_every_queue_job_completes(tmp_path):
    queue, _, coordinator, plan = setup(tmp_path)
    result = coordinator.submit(plan)
    for expected_step in ("plan", "research", "review"):
        step = next(item for item in result["steps"] if item["step_id"] == expected_step)
        complete_job(queue, step["job_id"])
        result = coordinator.refresh("core-team", "run-1")
    assert result["status"] == "completed"
    assert all(step["status"] == "completed" for step in result["steps"])


def test_legacy_team_run_coordinator_rejects_non_sqlite_metadata_backend():
    from agent_team_manager import AgentTeamManager
    from worker_runtime import WorkerRegistry

    class PortableQueue:
        def enqueue(self, *args, **kwargs): return {"created": True, "job": {}}
        def claim_next(self, *args, **kwargs): return None
        def heartbeat(self, *args, **kwargs): return False
        def complete(self, *args, **kwargs): return {}
        def fail(self, *args, **kwargs): return {}
        def get(self, *args, **kwargs): return None
        def list_jobs(self, *args, **kwargs): return []

    manager = AgentTeamManager(WorkerRegistry(), PortableQueue())
    with pytest.raises(TypeError, match="SQLite-only"):
        TeamRunCoordinator(manager)
