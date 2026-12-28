import pytest

from planning_service import PlanningService


class FakePlanningEngine:
    def __init__(self):
        self.calls = 0

    def advance_all(self, builder, *, max_goals):
        self.calls += 1
        assert callable(builder)
        assert max_goals == 3
        return {"processed": 2, "completed": 1, "blocked": 0, "errors": 1}


def test_planning_service_runs_bounded_repeating_cycles():
    engine = FakePlanningEngine()
    service = PlanningService(
        engine, lambda objective, context: (),
        interval_seconds=1, max_goals_per_cycle=3,
    )
    result = service.run_forever(max_cycles=2)
    assert engine.calls == 2
    result_without_timestamp = dict(result)
    error_at = result_without_timestamp.pop("last_error_at")
    assert result_without_timestamp == {
        "status": "stopped", "cycles": 2, "processed_goals": 4,
        "completed_goals": 2, "blocked_goals": 0, "errors": 2,
        "intake_errors": 0, "planning_errors": 2,
        "last_error_stage": "planning",
        "last_error_type": "PlanningEngineReportedError",
        "last_error_goal_id": None,
        "failed_goals": [],
        "goal_status_counts": {
            "pending": 0, "queued": 0, "running": 0, "completed": 0,
            "blocked": 0, "error": 0, "unknown": 0,
        },
    }
    assert isinstance(error_at, (int, float)) and error_at > 0


@pytest.mark.parametrize("interval", [0, 0.5, 3601, True, "5"])
def test_planning_service_rejects_invalid_intervals(interval):
    with pytest.raises(ValueError):
        PlanningService(FakePlanningEngine(), lambda objective, context: (), interval_seconds=interval)


@pytest.mark.parametrize("max_cycles", [0, -1, True, "2"])
def test_planning_service_rejects_invalid_cycle_limits(max_cycles):
    service = PlanningService(FakePlanningEngine(), lambda objective, context: ())
    with pytest.raises(ValueError):
        service.run_forever(max_cycles=max_cycles)


def test_planning_service_runs_goal_intake_before_each_planning_cycle():
    engine = FakePlanningEngine()
    calls = []
    service = PlanningService(
        engine, lambda objective, context: (),
        interval_seconds=1, max_goals_per_cycle=3,
        before_cycle=lambda: calls.append("intake"),
    )
    result = service.run_forever(max_cycles=2)
    assert calls == ["intake", "intake"]
    assert engine.calls == 2
    assert result["cycles"] == 2



class FailingIntakeEngine(FakePlanningEngine):
    def advance_all(self, builder, *, max_goals):
        self.calls += 1
        return {"processed": 0, "completed": 0, "blocked": 0, "errors": 0}


def test_planning_service_reports_intake_error_stage_and_type_without_exception_text():
    engine = FailingIntakeEngine()

    def fail_intake():
        raise RuntimeError("database URL contains sensitive connection details")

    service = PlanningService(
        engine, lambda objective, context: (),
        interval_seconds=1, before_cycle=fail_intake,
    )
    result = service.run_forever(max_cycles=1)

    assert result["errors"] == 1
    assert result["intake_errors"] == 1
    assert result["planning_errors"] == 0
    assert result["last_error_stage"] == "intake"
    assert result["last_error_type"] == "RuntimeError"
    assert "sensitive" not in str(result)


def test_planning_service_reports_unexpected_planning_exception_type():
    class BrokenEngine:
        def advance_all(self, builder, *, max_goals):
            raise TimeoutError("internal details must not be copied into health output")

    service = PlanningService(BrokenEngine(), lambda objective, context: ())
    result = service.run_forever(max_cycles=1)

    assert result["errors"] == 1
    assert result["planning_errors"] == 1
    assert result["last_error_stage"] == "planning"
    assert result["last_error_type"] == "TimeoutError"
    assert "internal details" not in str(result)


def test_planning_service_surfaces_safe_goal_error_identity_and_type():
    class FailedGoalEngine:
        def advance_all(self, builder, *, max_goals):
            return {
                "processed": 1, "completed": 0, "blocked": 0, "errors": 1,
                "last_error_type": "PlanningError",
                "last_error_goal_id": "goal_safe_123",
                "failed_goals": [
                    {"goal_id": "goal_safe_123", "status": "error", "error_type": "PlanningError"}
                ],
            }

    service = PlanningService(FailedGoalEngine(), lambda objective, context: ())
    result = service.run_forever(max_cycles=1)
    assert result["last_error_type"] == "PlanningError"
    assert result["last_error_goal_id"] == "goal_safe_123"
    assert result["failed_goals"] == [{
        "goal_id": "goal_safe_123", "status": "error", "error_type": "PlanningError",
    }]
    assert "exception message" not in str(result)


def test_planning_service_bounds_and_sanitizes_failed_goal_diagnostics():
    class ManyFailedGoalsEngine:
        def advance_all(self, builder, *, max_goals):
            return {
                "processed": 150, "completed": 0, "blocked": 0, "errors": 150,
                "failed_goals": [
                    {"goal_id": f"goal-{index}", "status": "error",
                     "error_type": "E" * 100, "exception": "must not escape"}
                    for index in range(150)
                ],
            }

    result = PlanningService(
        ManyFailedGoalsEngine(), lambda objective, context: (),
    ).run_forever(max_cycles=1)

    assert len(result["failed_goals"]) == 100
    assert result["failed_goals"][0]["goal_id"] == "goal-50"
    assert len(result["failed_goals"][-1]["error_type"]) == 80
    assert all(set(item) == {"goal_id", "status", "error_type"} for item in result["failed_goals"])
    assert "must not escape" not in str(result)


def test_planning_service_reports_current_goal_status_distribution():
    class GoalStatusEngine:
        def advance_all(self, builder, *, max_goals):
            return {
                "processed": 5, "completed": 1, "blocked": 1, "errors": 0,
                "goals": [
                    {"goal_id": "goal-a", "status": "queued"},
                    {"goal_id": "goal-b", "status": "running"},
                    {"goal_id": "goal-c", "status": "pending"},
                    {"goal_id": "goal-d", "status": "completed"},
                    {"goal_id": "goal-e", "status": "blocked"},
                    {"goal_id": "goal-f", "status": "unexpected"},
                ],
            }

    result = PlanningService(
        GoalStatusEngine(), lambda objective, context: (),
    ).run_forever(max_cycles=1)

    assert result["goal_status_counts"] == {
        "pending": 1, "queued": 1, "running": 1, "completed": 1,
        "blocked": 1, "error": 0, "unknown": 1,
    }
