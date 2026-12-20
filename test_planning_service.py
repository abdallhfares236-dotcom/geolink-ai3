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
    assert result == {
        "status": "stopped", "cycles": 2, "processed_goals": 4,
        "completed_goals": 2, "blocked_goals": 0, "errors": 2,
    }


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
