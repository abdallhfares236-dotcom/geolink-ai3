import pytest

from agent_team_manager import AgentTeamManager, TeamDefinition, TeamPlanStep
from task_queue import SQLiteTaskQueue
from worker_runtime import WorkerDefinition, WorkerRegistry


def setup_manager(tmp_path):
    queue = SQLiteTaskQueue(str(tmp_path / "teams.sqlite3"))
    workers = WorkerRegistry()
    workers.register(WorkerDefinition("planner-1", "Planner", "planner", ("plan",)), lambda p, c: {})
    workers.register(WorkerDefinition("researcher-1", "Researcher", "researcher", ("research",)), lambda p, c: {})
    workers.register(WorkerDefinition("reviewer-1", "Reviewer", "reviewer", ("review",)), lambda p, c: {})
    manager = AgentTeamManager(workers, queue)
    manager.register_team(TeamDefinition("core-team", "Core team", ("planner-1", "researcher-1", "reviewer-1")))
    return manager, queue


def test_register_and_list_team(tmp_path):
    manager, _ = setup_manager(tmp_path)
    assert manager.get_team("core-team").worker_ids == ("planner-1", "researcher-1", "reviewer-1")
    assert manager.list_teams()[0]["team_id"] == "core-team"


def test_team_rejects_unknown_or_duplicate_workers(tmp_path):
    queue = SQLiteTaskQueue(str(tmp_path / "jobs.sqlite3"))
    workers = WorkerRegistry()
    manager = AgentTeamManager(workers, queue)
    with pytest.raises(ValueError, match="not registered"):
        manager.register_team(TeamDefinition("bad-team", "Bad", ("missing-1",)))
    with pytest.raises(ValueError, match="duplicate worker"):
        manager.register_team(TeamDefinition("bad-team", "Bad", ("x-worker", "x-worker")))


def test_plan_requires_member_and_matching_worker_route(tmp_path):
    manager, _ = setup_manager(tmp_path)
    with pytest.raises(ValueError, match="not a member"):
        manager.create_plan("core-team", "run-1", [
            TeamPlanStep("step-a", "coder-1", "code", {})
        ])
    with pytest.raises(ValueError, match="not registered for"):
        manager.create_plan("core-team", "run-1", [
            TeamPlanStep("step-a", "planner-1", "research", {})
        ])


def test_plan_requires_dependencies_to_be_declared_earlier(tmp_path):
    manager, _ = setup_manager(tmp_path)
    with pytest.raises(ValueError, match="earlier steps"):
        manager.create_plan("core-team", "run-1", [
            TeamPlanStep("step-b", "reviewer-1", "review", {}, ("step-a",)),
            TeamPlanStep("step-a", "planner-1", "plan", {}),
        ])


def test_plan_rejects_duplicate_step_ids_and_unknown_team(tmp_path):
    manager, _ = setup_manager(tmp_path)
    with pytest.raises(ValueError, match="not registered"):
        manager.create_plan("unknown-team", "run-1", [TeamPlanStep("step-a", "planner-1", "plan", {})])
    with pytest.raises(ValueError, match="duplicate step_id"):
        manager.create_plan("core-team", "run-1", [
            TeamPlanStep("step-a", "planner-1", "plan", {}),
            TeamPlanStep("step-a", "reviewer-1", "review", {}),
        ])


def test_enqueue_only_releases_ready_steps_and_is_idempotent(tmp_path):
    manager, queue = setup_manager(tmp_path)
    plan = manager.create_plan("core-team", "run-42", [
        TeamPlanStep("plan", "planner-1", "plan", {"goal": "design"}),
        TeamPlanStep("research", "researcher-1", "research", {"topic": "agents"}, ("plan",)),
        TeamPlanStep("review", "reviewer-1", "review", {"artifact": "report"}, ("research",)),
    ])

    first = manager.enqueue_ready_steps(plan)
    again = manager.enqueue_ready_steps(plan)
    assert [item["step_id"] for item in first] == ["plan"]
    assert first[0]["created"] is True
    assert again[0]["created"] is False
    assert len(queue.list_jobs()) == 1

    second = manager.enqueue_ready_steps(plan, completed_step_ids=("plan",))
    assert [item["step_id"] for item in second] == ["research"]
    third = manager.enqueue_ready_steps(plan, completed_step_ids=("plan", "research"))
    assert [item["step_id"] for item in third] == ["review"]
    assert len(queue.list_jobs()) == 3


def test_completed_steps_must_belong_to_plan(tmp_path):
    manager, _ = setup_manager(tmp_path)
    plan = manager.create_plan("core-team", "run-1", [
        TeamPlanStep("plan", "planner-1", "plan", {})
    ])
    with pytest.raises(ValueError, match="outside this plan"):
        manager.enqueue_ready_steps(plan, completed_step_ids=("foreign",))



def test_team_rejects_non_string_worker_ids_without_type_error(tmp_path):
    queue = SQLiteTaskQueue(str(tmp_path / "invalid-team.sqlite3"))
    manager = AgentTeamManager(WorkerRegistry(), queue)
    with pytest.raises(ValueError, match="worker ids must be non-empty strings"):
        manager.register_team(TeamDefinition("bad-team", "Bad", ([],)))


def test_plan_rejects_non_string_dependencies_before_set_operations(tmp_path):
    manager, _ = setup_manager(tmp_path)
    with pytest.raises(ValueError, match="valid step id strings"):
        manager.create_plan("core-team", "run-1", [
            TeamPlanStep("step-a", "planner-1", "plan", {}),
            TeamPlanStep("step-b", "researcher-1", "research", {}, ([],)),
        ])


def test_completed_steps_must_be_dependency_closed(tmp_path):
    manager, _ = setup_manager(tmp_path)
    plan = manager.create_plan("core-team", "run-1", [
        TeamPlanStep("plan", "planner-1", "plan", {}),
        TeamPlanStep("research", "researcher-1", "research", {}, ("plan",)),
    ])
    with pytest.raises(ValueError, match="all of their dependencies"):
        manager.enqueue_ready_steps(plan, completed_step_ids=("research",))


def test_enqueue_revalidates_manually_constructed_plans(tmp_path):
    from agent_team_manager import TeamPlan

    manager, _ = setup_manager(tmp_path)
    forged = TeamPlan("core-team", "run-1", (
        TeamPlanStep("step-a", "planner-1", "research", {}),
    ))
    with pytest.raises(ValueError, match="not registered for"):
        manager.enqueue_ready_steps(forged)


def test_completed_step_ids_reject_non_string_values(tmp_path):
    manager, _ = setup_manager(tmp_path)
    plan = manager.create_plan("core-team", "run-1", [
        TeamPlanStep("plan", "planner-1", "plan", {}),
    ])
    with pytest.raises(ValueError, match="only strings"):
        manager.enqueue_ready_steps(plan, completed_step_ids=([],))
