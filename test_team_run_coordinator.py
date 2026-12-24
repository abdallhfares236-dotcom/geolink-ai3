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



def test_independent_steps_are_released_in_bounded_parallel_batches(tmp_path):
    queue, manager, coordinator, _ = setup(tmp_path)
    plan = manager.create_plan("core-team", "parallel-run", [
        TeamPlanStep("plan", "planner-1", "plan", {"goal": "design"}),
        TeamPlanStep("research", "researcher-1", "research", {"topic": "agents"}),
        TeamPlanStep("review", "reviewer-1", "review", {"artifact": "report"}),
    ])

    first = coordinator.submit(plan, max_parallel_steps=2)
    assert [step["status"] for step in first["steps"]] == ["queued", "queued", "pending"]
    assert len(queue.list_jobs()) == 2

    complete_job(queue, first["steps"][0]["job_id"])
    # The configured cap is durable: a normal refresh must not silently
    # expand the run back to the default capacity of four.
    second = coordinator.refresh("core-team", "parallel-run")
    assert [step["status"] for step in second["steps"]] == ["completed", "queued", "queued"]
    assert len(queue.list_jobs()) == 3


def test_running_and_queued_jobs_both_consume_parallel_capacity(tmp_path):
    queue, manager, coordinator, _ = setup(tmp_path)
    plan = manager.create_plan("core-team", "capacity-run", [
        TeamPlanStep("plan", "planner-1", "plan", {"goal": "design"}),
        TeamPlanStep("research", "researcher-1", "research", {"topic": "agents"}),
        TeamPlanStep("review", "reviewer-1", "review", {"artifact": "report"}),
    ])

    first = coordinator.submit(plan, max_parallel_steps=2)
    claimed = queue.claim_next("capacity-worker", lease_seconds=30)
    assert claimed is not None
    assert claimed["id"] == first["steps"][0]["job_id"]

    refreshed = coordinator.refresh("core-team", "capacity-run", max_parallel_steps=2)
    assert [step["status"] for step in refreshed["steps"]] == ["running", "queued", "pending"]
    assert len(queue.list_jobs()) == 2


def test_parallel_capacity_rejects_invalid_values(tmp_path):
    _, _, coordinator, plan = setup(tmp_path)
    for invalid in (0, -1, 65, True, 1.5, "2"):
        with pytest.raises(ValueError, match="max_parallel_steps"):
            coordinator.submit(plan, max_parallel_steps=invalid)
