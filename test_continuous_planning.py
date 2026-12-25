from concurrent.futures import ThreadPoolExecutor
import threading
import time

from agent_team_manager import AgentTeamManager, TeamDefinition, TeamPlanStep
from continuous_planning import ContinuousPlanningEngine
from task_queue import SQLiteTaskQueue
from worker_runtime import WorkerDefinition, WorkerRegistry


def _engine(tmp_path):
    queue = SQLiteTaskQueue(str(tmp_path / "queue.sqlite3"))
    workers = WorkerRegistry()
    workers.register(
        WorkerDefinition(
            worker_id="worker_a", name="Worker A", role="general",
            task_types=("work.task",), model_provider="mock",
        ),
        lambda payload, context: {"ok": True},
    )
    manager = AgentTeamManager(workers, queue)
    manager.register_team(TeamDefinition("core_team", "Core team", ("worker_a",)))
    engine = ContinuousPlanningEngine(manager, str(tmp_path / "plans.sqlite3"))
    return queue, engine


def _builder(objective, context):
    return (
        TeamPlanStep("step_a", "worker_a", "work.task", {"objective": objective}),
        TeamPlanStep("step_b", "worker_a", "work.task", {"objective": objective, "phase": 2},
                     depends_on=("step_a",)),
    )


def test_goal_dispatches_only_dependency_roots(tmp_path):
    queue, engine = _engine(tmp_path)
    state = engine.create_goal("goal_alpha", "Build a durable service", "core_team", _builder)
    assert state["status"] == "queued"
    assert [s["status"] for s in state["steps"]] == ["queued", "waiting"]
    assert len(queue.list_jobs()) == 1


def test_refresh_unlocks_dependents_only_from_completed_queue_record(tmp_path):
    queue, engine = _engine(tmp_path)
    engine.create_goal("goal_alpha", "Build a durable service", "core_team", _builder)
    job = queue.claim_next("worker-host-1", task_types=("work.task",))
    assert job is not None
    queue.complete(job["id"], "worker-host-1", {"verified": True},
                   lease_token=job["lease_token"])
    state = engine.dispatch_ready("goal_alpha")
    assert [s["status"] for s in state["steps"]] == ["completed", "queued"]
    assert len(queue.list_jobs()) == 2


def test_advance_replans_after_failure_and_preserves_verified_completion(tmp_path):
    queue, engine = _engine(tmp_path)
    engine.create_goal("goal_alpha", "Build a durable service", "core_team", _builder)
    first = queue.claim_next("worker-host-1", task_types=("work.task",))
    queue.complete(first["id"], "worker-host-1", {"verified": True},
                   lease_token=first["lease_token"])
    engine.dispatch_ready("goal_alpha")
    second = queue.claim_next("worker-host-1", task_types=("work.task",))
    queue.fail(second["id"], "worker-host-1", "transient failure",
               retryable=False, lease_token=second["lease_token"])

    def revised_builder(objective, context):
        assert context["verified_completed_step_ids"] == ["step_a"]
        return (
            TeamPlanStep("step_a", "worker_a", "work.task", {"objective": objective}),
            TeamPlanStep("step_b", "worker_a", "work.task", {"objective": objective, "revised": True},
                         depends_on=("step_a",)),
        )

    state = engine.advance("goal_alpha", revised_builder)
    assert state["revision"] == 2
    assert state["status"] == "queued"
    assert [s["status"] for s in state["steps"]] == ["completed", "queued"]
    assert len(queue.list_jobs()) == 3
    events = engine.list_events("goal_alpha")
    assert any(event["event_type"] == "plan_replanned" for event in events)


def test_replan_cannot_drop_a_completed_step(tmp_path):
    queue, engine = _engine(tmp_path)
    engine.create_goal("goal_alpha", "Build a durable service", "core_team", _builder)
    first = queue.claim_next("worker-host-1", task_types=("work.task",))
    queue.complete(first["id"], "worker-host-1", {"verified": True},
                   lease_token=first["lease_token"])

    def invalid_builder(objective, context):
        return (TeamPlanStep("step_b", "worker_a", "work.task", {"objective": objective}),)

    import pytest
    with pytest.raises(Exception, match="retain every verified completed"):
        engine.replan("goal_alpha", invalid_builder, reason="recover safely")


def test_plan_rejects_credential_like_payload_fields(tmp_path):
    import pytest
    from continuous_planning import PlanningError

    _, engine = _engine(tmp_path)

    def unsafe_builder(objective, context):
        return (TeamPlanStep(
            "step_a", "worker_a", "work.task",
            {"objective": objective, "api_key": "must-not-be-persisted"},
        ),)

    with pytest.raises(PlanningError, match="credential-like"):
        engine.create_goal("goal_secret", "Do safe work", "core_team", unsafe_builder)


def test_continuous_planning_bounds_parallel_roots_and_refills_capacity(tmp_path):
    queue, engine = _engine(tmp_path)

    def wide_builder(objective, context):
        return tuple(
            TeamPlanStep(f"step_{letter}", "worker_a", "work.task",
                         {"objective": objective, "index": index})
            for index, letter in enumerate(("a", "b", "c", "d", "e"))
        )

    state = engine.create_goal("goal_wide", "Run independent work", "core_team", wide_builder)
    assert sum(step["status"] == "queued" for step in state["steps"]) == 4
    assert sum(step["status"] == "pending" for step in state["steps"]) == 1

    completed = queue.claim_next("worker-host-1", task_types=("work.task",))
    queue.complete(completed["id"], "worker-host-1", {"ok": True},
                   lease_token=completed["lease_token"])
    state = engine.dispatch_ready("goal_wide", max_parallel_steps=4)
    assert sum(step["status"] in {"queued", "running"} for step in state["steps"]) == 4
    assert sum(step["status"] == "completed" for step in state["steps"]) == 1


def test_replan_cannot_relabel_completed_step_as_different_work(tmp_path):
    import pytest
    from continuous_planning import PlanningError

    queue, engine = _engine(tmp_path)
    engine.create_goal("goal_relabel", "Build a durable service", "core_team", _builder)
    job = queue.claim_next("worker-host-1", task_types=("work.task",))
    queue.complete(job["id"], "worker-host-1", {"verified": True},
                   lease_token=job["lease_token"])

    def changed_completed_builder(objective, context):
        return (
            TeamPlanStep("step_a", "worker_a", "work.task",
                         {"objective": objective, "different": True}),
            TeamPlanStep("step_b", "worker_a", "work.task", {"objective": objective, "phase": 2},
                         depends_on=("step_a",)),
        )

    with pytest.raises(PlanningError, match="cannot rewrite a verified completed step"):
        engine.replan("goal_relabel", changed_completed_builder, reason="replan safely")


def test_advance_all_runs_a_bounded_scheduled_cycle(tmp_path):
    queue, engine = _engine(tmp_path)
    engine.create_goal("goal_cycle", "Complete scheduled work", "core_team", _builder)
    first = queue.claim_next("worker-host-1", task_types=("work.task",))
    queue.complete(first["id"], "worker-host-1", {"ok": True},
                   lease_token=first["lease_token"])
    engine.dispatch_ready("goal_cycle")
    second = queue.claim_next("worker-host-1", task_types=("work.task",))
    queue.complete(second["id"], "worker-host-1", {"ok": True},
                   lease_token=second["lease_token"])

    cycle = engine.advance_all(_builder, max_goals=10)
    assert cycle["processed"] == 1
    assert cycle["completed"] == 1
    assert engine.list_goals() == []


def test_list_events_rejects_boolean_and_non_integer_limits(tmp_path):
    import pytest

    queue, engine = _engine(tmp_path)
    engine.create_goal("goal_events", "Record event history", "core_team", _builder)
    with pytest.raises(ValueError):
        engine.list_events("goal_events", True)
    with pytest.raises(ValueError):
        engine.list_events("goal_events", "10")


def test_advance_defers_replan_until_other_revision_jobs_are_terminal(tmp_path):
    queue, engine = _engine(tmp_path)

    def parallel_builder(objective, context):
        return (
            TeamPlanStep("step_a", "worker_a", "work.task",
                         {"objective": objective, "branch": "a"}),
            TeamPlanStep("step_b", "worker_a", "work.task",
                         {"objective": objective, "branch": "b"}),
        )

    engine.create_goal("goal_parallel_recovery", "Coordinate independent work",
                       "core_team", parallel_builder)
    failed = queue.claim_next("worker-host-1", task_types=("work.task",))
    assert failed["payload"]["_geolink"]["step_id"] == "step_a"
    queue.fail(failed["id"], "worker-host-1", "permanent failure",
               retryable=False, lease_token=failed["lease_token"])

    def revised_builder(objective, context):
        assert context["verified_completed_step_ids"] == ["step_b"]
        return (
            TeamPlanStep("step_a", "worker_a", "work.task",
                         {"objective": objective, "branch": "a-revised"}),
            TeamPlanStep("step_b", "worker_a", "work.task",
                         {"objective": objective, "branch": "b"}),
        )

    waiting = engine.advance("goal_parallel_recovery", revised_builder)
    assert waiting["revision"] == 1
    assert [step["status"] for step in waiting["steps"]] == ["failed", "queued"]
    assert len(queue.list_jobs()) == 2

    remaining = queue.claim_next("worker-host-2", task_types=("work.task",))
    assert remaining["payload"]["_geolink"]["step_id"] == "step_b"
    queue.complete(remaining["id"], "worker-host-2", {"verified": True},
                   lease_token=remaining["lease_token"])

    recovered = engine.advance("goal_parallel_recovery", revised_builder)
    assert recovered["revision"] == 2
    assert [step["status"] for step in recovered["steps"]] == ["queued", "completed"]
    assert len(queue.list_jobs()) == 3



def test_concurrent_dispatch_calls_are_serialized_per_engine_instance(tmp_path):
    _, engine = _engine(tmp_path)

    def wide_builder(objective, context):
        return tuple(
            TeamPlanStep(f"step_{index}", "worker_a", "work.task",
                         {"objective": objective, "index": index})
            for index in range(6)
        )

    engine.create_goal("goal_threaded", "Serialize planner transitions",
                       "core_team", wide_builder)
    original_snapshot = engine._snapshot
    active = 0
    max_active = 0
    guard = threading.Lock()

    def observed_snapshot(*args, **kwargs):
        nonlocal active, max_active
        with guard:
            active += 1
            max_active = max(max_active, active)
        try:
            time.sleep(0.04)
            return original_snapshot(*args, **kwargs)
        finally:
            with guard:
                active -= 1

    engine._snapshot = observed_snapshot
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda _: engine.dispatch_ready("goal_threaded"),
            range(2),
        ))

    assert max_active == 1
    assert all(result["goal_id"] == "goal_threaded" for result in results)


def test_replan_builder_receives_full_previous_step_payloads(tmp_path):
    queue, engine = _engine(tmp_path)
    engine.create_goal("goal_context", "Build a durable service", "core_team", _builder)
    captured = {}
    def builder(objective, context):
        captured.update(context)
        return _builder(objective, context)
    engine.replan("goal_context", builder, reason="recover after a blocked worker")
    assert len(captured["previous_steps"]) == 2
    assert captured["previous_steps"][0]["step_id"] == "step_a"
    assert captured["previous_steps"][0]["payload"]["objective"] == "Build a durable service"
    assert captured["replan_reason"] == "recover after a blocked worker"



def test_get_goal_includes_persisted_objective_for_replay_validation(tmp_path):
    queue, engine = _engine(tmp_path)
    objective = "Build a replay-safe durable service"
    engine.create_goal("goal_replay_objective", objective, "core_team", _builder)

    state = engine.get_goal("goal_replay_objective")

    assert state["goal_id"] == "goal_replay_objective"
    assert state["objective"] == objective
    engine.close()

def test_completed_step_approval_route_migration_requires_matching_legacy_payload_type():
    from continuous_planning import _is_approval_route_migration_only

    old = TeamPlanStep(
        "step_a", "worker_a", "ai.task",
        {"task_request": {"task_type": "ai.task", "task_id": "stable-task"}},
    )
    migrated = TeamPlanStep(
        "step_a", "worker_a", "ai.task.approved.openrouter",
        {"task_request": {
            "task_type": "ai.task.approved.openrouter", "task_id": "stable-task",
        }},
    )
    assert _is_approval_route_migration_only(old, migrated)

    mismatched_legacy = TeamPlanStep(
        "step_a", "worker_a", "ai.task",
        {"task_request": {"task_type": "ai.task.untrusted", "task_id": "stable-task"}},
    )
    assert not _is_approval_route_migration_only(mismatched_legacy, migrated)



def test_safe_planning_error_codes_are_allowlisted_and_do_not_leak_messages():
    from continuous_planning import _safe_planning_error_code

    assert _safe_planning_error_code(ValueError(
        "persisted specialist skill_id is not in the trusted skill registry"
    )) == "specialist_skill_untrusted"
    secret_like = "password=do-not-persist"
    assert _safe_planning_error_code(ValueError(secret_like)) == "value_error_unclassified"
    assert secret_like not in _safe_planning_error_code(ValueError(secret_like))
