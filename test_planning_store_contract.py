"""Contract checks shared by planning metadata persistence implementations."""
import pytest

from planning_store import PlanningStore, require_planning_store


class CompleteStore:
    """Concrete structural implementation; Protocol checks inspect class attributes."""

    def create_goal(self, **kwargs):
        return {}

    def get_goal(self, goal_id):
        return {}

    def publish_revision(self, **kwargs):
        return {}

    def get_plan_jobs(self, goal_id, revision):
        return []

    def get_completed_steps(self, goal_id, revision):
        return []

    def record_plan_jobs(self, **kwargs):
        return None

    def record_plan_dispatch(self, **kwargs):
        return None

    def update_plan_status(self, **kwargs):
        return None

    def list_goals(self, **kwargs):
        return []

    def append_event(self, **kwargs):
        return None

    def list_events(self, goal_id, *, limit=100):
        return []

    def acquire_scheduler_lease(self, **kwargs):
        return None

    def renew_scheduler_lease(self, **kwargs):
        return False

    def release_scheduler_lease(self, **kwargs):
        return False

    def enqueue_outbox(self, **kwargs):
        return False

    def claim_outbox(self, **kwargs):
        return []

    def mark_outbox_delivered(self, **kwargs):
        return False

    def close(self):
        return None


def test_complete_store_satisfies_runtime_protocol():
    store = CompleteStore()
    assert isinstance(store, PlanningStore)
    assert require_planning_store(store) is store


def test_incomplete_store_fails_closed_with_missing_operations():
    with pytest.raises(TypeError, match="planning store is missing required operations"):
        require_planning_store(object())


def test_incomplete_store_lists_missing_operations():
    with pytest.raises(TypeError) as error:
        require_planning_store(object())
    assert "create_goal" in str(error.value)
    assert "publish_revision" in str(error.value)
    assert "get_plan_jobs" in str(error.value)
    assert "mark_outbox_delivered" in str(error.value)
