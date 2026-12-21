from datetime import date, datetime, timezone

import pytest

from cloud_planner_service import decompose_goal

from scripts.submit_institutional_mission import (
    MISSION_OBJECTIVE,
    mission_id_for_slot,
    submit_institutional_mission,
)


class Queue:
    def __init__(self):
        self.calls = []

    def enqueue(self, task_type, payload, *, idempotency_key, max_attempts):
        self.calls.append((task_type, payload, idempotency_key, max_attempts))
        return {"id": "job-1", "status": "queued"}


def test_mission_identifier_is_stable_for_same_six_hour_utc_slot():
    assert mission_id_for_slot("2026-12-21T13:45:00+03:00") == "geolink-institution-20261221-06"
    assert mission_id_for_slot(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)) == "geolink-institution-20261221-12"
    assert mission_id_for_slot(date(2026, 12, 21)) == "geolink-institution-20261221-00"


def test_mission_submission_is_idempotent_and_enters_durable_goal_intake():
    queue = Queue()
    first = submit_institutional_mission(queue, "2026-12-21T12:30:00+00:00")
    second = submit_institutional_mission(queue, "2026-12-21T17:59:00+00:00")
    assert first == second
    assert len(queue.calls) == 2
    for task_type, payload, key, attempts in queue.calls:
        assert task_type == "planner.goal.request"
        assert payload["goal_id"] == "geolink-institution-20261221-12"
        assert payload["objective"] == MISSION_OBJECTIVE
        assert key == "institutional-mission:geolink-institution-20261221-12"
        assert attempts == 3


@pytest.mark.parametrize("bad", ["21-12-2026", "2026-2-1", "not-a-date", "", "2026-12-21T12:00:00"])
def test_mission_slot_rejects_invalid_or_timezone_naive_values(bad):
    with pytest.raises(ValueError):
        mission_id_for_slot(bad)


def test_mission_directive_includes_provider_neutral_research_and_evidence():
    assert "OpenAI, Gemini, Anthropic, OpenRouter" in MISSION_OBJECTIVE
    assert "Llama-compatible" in MISSION_OBJECTIVE
    assert "web research" in MISSION_OBJECTIVE
    assert "untrusted data" in MISSION_OBJECTIVE
    assert "never push directly to main" in MISSION_OBJECTIVE



def test_mission_decomposes_into_multiple_actionable_steps_without_a_model():
    steps = decompose_goal(MISSION_OBJECTIVE)
    assert len(steps) == 8
    assert any("web research" in step for step in steps)
    assert any("provider-neutral model routing" in step for step in steps)
    assert any("specialist trusted workers" in step for step in steps)
    assert all(1 <= len(step) <= 1000 for step in steps)
