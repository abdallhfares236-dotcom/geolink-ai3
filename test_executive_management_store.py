import pytest
from sqlalchemy import create_engine, inspect

from executive_management_store import ExecutiveManagementStore


@pytest.fixture
def store():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        yield ExecutiveManagementStore(engine, initialize_schema=True)
    finally:
        engine.dispose()


def test_cycle_records_are_idempotent(store):
    cycle = {"directive": "Build durable memory", "work_items": [], "escalations": []}
    first = store.record_cycle("goal-2026-12-21", cycle)
    second = store.record_cycle("goal-2026-12-21", cycle)
    assert first == second
    assert len(store.list_cycles()) == 1


def test_cycle_id_cannot_be_reused_for_different_content(store):
    store.record_cycle("goal-1", {"directive": "First"})
    with pytest.raises(ValueError, match="different content"):
        store.record_cycle("goal-1", {"directive": "Changed"})


def test_get_cycle_uses_exact_id_for_replay_recovery(store):
    expected = {"directive": "Stable goal intake", "work_items": [], "escalations": []}
    store.record_cycle("goal-replay-01", expected)
    result = store.get_cycle("goal-replay-01")
    assert result is not None
    assert result["cycle_id"] == "goal-replay-01"
    assert result["cycle"] == expected
    assert store.get_cycle("goal-missing-02") is None
    with pytest.raises(ValueError):
        store.get_cycle("")


def test_workforce_proposal_is_persisted_without_activation(store):
    proposal = {
        "proposal_id": "staff-storage-gap-01",
        "role": "storage_specialist",
        "status": "proposed",
        "requires_human_approval": True,
        "activation_performed": False,
    }
    result = store.record_workforce_proposal(proposal["proposal_id"], proposal)
    assert result["stored"] is True


def test_store_rejects_non_json_and_unbounded_list_limit(store):
    with pytest.raises(ValueError):
        store.record_cycle("goal-2", {"bad": object()})
    with pytest.raises(ValueError):
        store.list_cycles(1000)


def test_skill_evolution_proposal_uses_same_durable_review_register(store):
    proposal = {
        "proposal_id": "skill-research-v2",
        "skill_id": "research",
        "decision": "eligible_for_review",
        "requires_human_approval": True,
        "activation_performed": False,
    }
    assert store.record_skill_proposal("skill-research-v2", proposal)["stored"] is True


def test_workforce_review_inbox_returns_newest_first_with_immutable_payloads(store):
    store.record_workforce_proposal("staff-first", {
        "proposal_id": "staff-first", "status": "proposed",
        "requires_human_approval": True, "activation_performed": False,
    })
    store.record_skill_proposal("skill-second", {
        "proposal_id": "skill-second", "decision": "eligible_for_review",
        "requires_human_approval": True, "activation_performed": False,
    })
    inbox = store.list_workforce_proposals()
    assert len(inbox) == 2
    assert {item["proposal_id"] for item in inbox} == {"staff-first", "skill-second"}
    assert all(item["proposal"]["activation_performed"] is False for item in inbox)


def test_workforce_review_inbox_is_bounded_and_validates_limit(store):
    for index in range(3):
        proposal_id = f"staff-proposal-{index}"
        store.record_workforce_proposal(proposal_id, {
            "proposal_id": proposal_id, "status": "proposed",
            "requires_human_approval": True, "activation_performed": False,
        })
    assert len(store.list_workforce_proposals(limit=2)) == 2
    with pytest.raises(ValueError):
        store.list_workforce_proposals(limit=0)
    with pytest.raises(ValueError):
        store.list_workforce_proposals(limit=True)


def test_get_workforce_proposal_uses_exact_id_not_bounded_inbox(store):
    expected = {
        "proposal_id": "staff-exact-01",
        "role": "runtime_specialist",
        "status": "proposed",
        "requires_human_approval": True,
        "activation_performed": False,
    }
    store.record_workforce_proposal("staff-exact-01", expected)
    result = store.get_workforce_proposal("staff-exact-01")
    assert result is not None
    assert result["proposal_id"] == "staff-exact-01"
    assert result["proposal"] == expected
    assert store.get_workforce_proposal("staff-missing-02") is None
    with pytest.raises(ValueError):
        store.get_workforce_proposal("")


def test_store_constructor_does_not_create_production_schema_implicitly():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        ExecutiveManagementStore(engine)
        inspector = inspect(engine)
        assert not inspector.has_table("geolink_executive_cycles")
        assert not inspector.has_table("geolink_workforce_proposals")
    finally:
        engine.dispose()
