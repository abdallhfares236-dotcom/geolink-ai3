"""Contract checks shared by planning metadata persistence implementations."""
import pytest
from planning_store import PlanningStore, require_planning_store

class CompleteStore:
    def __getattr__(self, name):
        if name in {
            "create_goal", "get_goal", "publish_revision", "append_event",
            "list_events", "acquire_scheduler_lease", "renew_scheduler_lease",
            "release_scheduler_lease", "enqueue_outbox", "claim_outbox",
            "mark_outbox_delivered", "close",
        }:
            return lambda *args, **kwargs: None
        raise AttributeError(name)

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
    assert "mark_outbox_delivered" in str(error.value)
