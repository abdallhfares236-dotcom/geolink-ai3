from datetime import date

import pytest

from scripts.submit_institutional_mission import (
    MISSION_OBJECTIVE,
    mission_id_for_date,
    submit_institutional_mission,
)


class Queue:
    def __init__(self):
        self.calls = []

    def enqueue(self, task_type, payload, *, idempotency_key, max_attempts):
        self.calls.append((task_type, payload, idempotency_key, max_attempts))
        return {"id": "job-1", "status": "queued"}


def test_mission_identifier_is_stable_for_same_utc_day():
    assert mission_id_for_date("2026-12-21") == "geolink-institution-20261221"
    assert mission_id_for_date(date(2026, 12, 21)) == "geolink-institution-20261221"


def test_mission_submission_is_idempotent_and_enters_durable_goal_intake():
    queue = Queue()
    first = submit_institutional_mission(queue, "2026-12-21")
    second = submit_institutional_mission(queue, "2026-12-21")
    assert first == second
    assert len(queue.calls) == 2
    for task_type, payload, key, attempts in queue.calls:
        assert task_type == "planner.goal.request"
        assert payload["goal_id"] == "geolink-institution-20261221"
        assert payload["objective"] == MISSION_OBJECTIVE
        assert key == "institutional-mission:geolink-institution-20261221"
        assert attempts == 3


@pytest.mark.parametrize("bad", ["21-12-2026", "2026-2-1", "not-a-date", ""])
def test_mission_date_rejects_non_iso_values(bad):
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        mission_id_for_date(bad)


def test_mission_directive_includes_provider_neutral_research_and_evidence():
    assert "OpenAI, Gemini, Anthropic, OpenRouter" in MISSION_OBJECTIVE
    assert "Llama-compatible" in MISSION_OBJECTIVE
    assert "web research" in MISSION_OBJECTIVE
    assert "untrusted data" in MISSION_OBJECTIVE
    assert "never push directly to main" in MISSION_OBJECTIVE
