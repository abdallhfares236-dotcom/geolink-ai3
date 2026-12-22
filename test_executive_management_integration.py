import json

from cloud_planner_service import process_goal_requests
from continuous_planning import PlanningError


class FakeQueue:
    def __init__(self):
        self.events = []
        self.delivered = False

    def claim_next(self, owner, *, lease_seconds, task_types):
        if self.delivered:
            return None
        self.delivered = True
        return {
            "id": "queue-job-1",
            "lease_token": "lease-1",
            "payload": {
                "goal_id": "geolink-institution-20261221-12",
                "objective": "Build reliable durable storage and management.",
            },
        }

    def complete(self, job_id, owner, result, *, lease_token):
        self.events.append(("complete", job_id, result, lease_token))

    def fail(self, *args, **kwargs):
        self.events.append(("fail", args, kwargs))


class FakePlanningEngine:
    def get_goal(self, goal_id):
        raise PlanningError("goal was not found")

    def create_goal(self, goal_id, encoded, team_id, builder):
        payload = json.loads(encoded)
        return {
            "status": "accepted",
            "revision": 1,
            "steps": [{"task_id": "step-1", "objective": payload["objective"]}],
        }


class FakeExecutiveStore:
    def __init__(self, events):
        self.events = events

    def get_cycle(self, cycle_id):
        for event in self.events:
            if event[0] == "executive_cycle" and event[1] == cycle_id:
                return {"cycle_id": cycle_id, "cycle": event[2]}
        return None

    def record_cycle(self, cycle_id, cycle):
        self.events.append(("executive_cycle", cycle_id, cycle))
        return {"record_id": cycle_id, "stored": True}


def test_goal_intake_persists_executive_cycle_before_acknowledging_queue_job():
    queue = FakeQueue()
    store = FakeExecutiveStore(queue.events)
    result = process_goal_requests(
        queue, FakePlanningEngine(), limit=1, executive_store=store,
    )
    assert result == {"claimed": 1, "created": 1, "failed": 0}
    assert [event[0] for event in queue.events] == ["executive_cycle", "complete"]
    cycle = queue.events[0][2]
    assert cycle["directive"] == "Build reliable durable storage and management."
    assert cycle["policy"]["forbid_direct_main_writes"] is True
    assert queue.events[1][3] == "lease-1"
