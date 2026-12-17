import pytest

from external_handoff_store import (
    ExternalHandoffStore, HandoffConflict, HandoffNotFound,
)

def make_envelope(**overrides):
    value = {
        "correlation_id": "corr-store-1",
        "idempotency_key": "idem-store-1",
        "actor_id": "operator-1",
        "created_at": "2026-12-17T12:00:00Z",
        "request": {
            "task_id": "task-store-1", "task_type": "research.web",
            "objective": "Sensitive objective text must not be persisted",
            "project_id": "project-1", "idempotency_key": "idem-task-store-1",
        },
    }
    value.update(overrides)
    return value

def test_receive_persists_metadata_digest_not_prompt_and_is_idempotent(tmp_path):
    store = ExternalHandoffStore(str(tmp_path / "handoffs.sqlite3"))
    first = store.receive(make_envelope())
    duplicate = store.receive(make_envelope())
    assert first["state"] == "received"
    assert duplicate["correlation_id"] == first["correlation_id"]
    assert len(store.list_events("corr-store-1")) == 1
    raw = (tmp_path / "handoffs.sqlite3").read_bytes()
    assert b"Sensitive objective text" not in raw

def test_idempotency_key_reuse_with_different_payload_is_rejected(tmp_path):
    store = ExternalHandoffStore(str(tmp_path / "handoffs.sqlite3"))
    store.receive(make_envelope())
    changed = make_envelope(request={
        "task_id": "task-store-1", "task_type": "research.web",
        "objective": "Different objective", "project_id": "project-1",
        "idempotency_key": "idem-task-store-1",
    })
    with pytest.raises(HandoffConflict):
        store.receive(changed)

def test_lifecycle_requires_legal_compare_and_swap_transitions(tmp_path):
    store = ExternalHandoffStore(str(tmp_path / "handoffs.sqlite3"))
    store.receive(make_envelope())
    with pytest.raises(HandoffConflict):
        store.transition("corr-store-1", expected_state="received",
                         to_state="completed", actor_id="operator-1")
    store.transition("corr-store-1", expected_state="received",
                     to_state="authorized", actor_id="operator-1",
                     details={"decision_code": "approval.granted"})
    store.transition("corr-store-1", expected_state="authorized",
                     to_state="dispatched", actor_id="operator-1",
                     details={"provider_id": "mock", "attempt": 1})
    store.transition("corr-store-1", expected_state="dispatched",
                     to_state="running", actor_id="worker-1")
    store.transition("corr-store-1", expected_state="running",
                     to_state="completed", actor_id="worker-1")
    assert store.get("corr-store-1")["state"] == "completed"
    assert [event["to_state"] for event in store.list_events("corr-store-1")] == [
        "received", "authorized", "dispatched", "running", "completed"
    ]

def test_stale_transition_and_terminal_state_cannot_be_reopened(tmp_path):
    store = ExternalHandoffStore(str(tmp_path / "handoffs.sqlite3"))
    store.receive(make_envelope())
    store.transition("corr-store-1", expected_state="received",
                     to_state="blocked", actor_id="operator-1")
    with pytest.raises(HandoffConflict):
        store.transition("corr-store-1", expected_state="received",
                         to_state="authorized", actor_id="operator-1")
    with pytest.raises(HandoffConflict):
        store.transition("corr-store-1", expected_state="blocked",
                         to_state="authorized", actor_id="operator-1")

def test_event_details_reject_prompt_secret_or_unbounded_fields(tmp_path):
    store = ExternalHandoffStore(str(tmp_path / "handoffs.sqlite3"))
    store.receive(make_envelope())
    with pytest.raises(ValueError):
        store.transition("corr-store-1", expected_state="received",
                         to_state="blocked", actor_id="operator-1",
                         details={"prompt": "must not be logged"})
    with pytest.raises(ValueError):
        store.transition("corr-store-1", expected_state="received",
                         to_state="blocked", actor_id="operator-1",
                         details={"attempt": 0})

def test_store_persists_across_reopen_and_rejects_unknown_ids(tmp_path):
    path = str(tmp_path / "handoffs.sqlite3")
    ExternalHandoffStore(path).receive(make_envelope())
    reopened = ExternalHandoffStore(path)
    assert reopened.get("corr-store-1")["state"] == "received"
    with pytest.raises(HandoffNotFound):
        reopened.get("missing-correlation")
    with pytest.raises(ValueError):
        ExternalHandoffStore(":memory:")
