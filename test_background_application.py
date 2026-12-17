import json

import pytest

from agent_team_manager import TeamDefinition
from background_application import build_background_application
from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry


class FakeQueue:
    def __init__(self):
        self.jobs = {}
        self.next_id = 0

    def enqueue(self, task_type, payload, *, idempotency_key=None, max_attempts=3, delay_seconds=0):
        existing = next((j for j in self.jobs.values() if j["idempotency_key"] == idempotency_key), None)
        if existing:
            return {"created": False, "job": dict(existing)}
        self.next_id += 1
        job = {
            "id": f"job-{self.next_id}", "task_type": task_type,
            "payload": payload, "status": "queued", "idempotency_key": idempotency_key,
        }
        self.jobs[job["id"]] = job
        return {"created": True, "job": dict(job)}

    def get(self, job_id):
        item = self.jobs.get(job_id)
        return dict(item) if item else None

    def claim_next(self, *args, **kwargs):
        return None

    def heartbeat(self, *args, **kwargs):
        return True

    def complete(self, *args, **kwargs):
        raise NotImplementedError

    def fail(self, *args, **kwargs):
        raise NotImplementedError

    def list_jobs(self, limit=100):
        return list(self.jobs.values())[:limit]


class FakeWorkerService:
    def __init__(self, queue, registry):
        self.dispatcher = WorkerDispatcher(queue, registry)
        self.stop_requested = False

    def run_forever(self):
        return {"status": "stopped"}

    def request_stop(self):
        self.stop_requested = True

    def close(self):
        pass


def make_worker_service():
    queue = FakeQueue()
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition(
            worker_id="research-worker",
            name="Research worker",
            role="researcher",
            task_types=("research.task",),
        ),
        lambda payload, context: {"status": "ok"},
    )
    return FakeWorkerService(queue, registry)


def plan_generator(objective, context):
    return json.dumps({
        "steps": [{
            "step_id": "research",
            "worker_id": "research-worker",
            "task_type": "research.task",
            "payload": {"objective": objective},
            "depends_on": [],
        }]
    })


def test_composition_root_registers_team_and_persists_goal(tmp_path):
    service = make_worker_service()
    app = build_background_application(
        service,
        team=TeamDefinition("research-team", "Research team", ("research-worker",)),
        plan_generator=plan_generator,
        planning_database_path=str(tmp_path / "plans.sqlite3"),
        planning_interval_seconds=1,
    )

    result = app.submit_goal("market-study", "Research the market")

    assert result["status"] == "queued"
    assert result["steps"][0]["status"] == "queued"
    assert app.get_goal("market-study")["goal_id"] == "market-study"
    assert app.list_goals()[0]["team_id"] == "research-team"
    assert app.health_snapshot()["status"] == "not_started"


def test_composition_root_rejects_unregistered_team_workers(tmp_path):
    service = make_worker_service()
    with pytest.raises(ValueError, match="worker is not registered"):
        build_background_application(
            service,
            team=TeamDefinition("research-team", "Research team", ("unknown-worker",)),
            plan_generator=plan_generator,
            planning_database_path=str(tmp_path / "plans.sqlite3"),
        )


def test_goal_payload_rejects_credential_like_fields(tmp_path):
    service = make_worker_service()

    def unsafe_plan(objective, context):
        return json.dumps({"steps": [{
            "step_id": "research",
            "worker_id": "research-worker",
            "task_type": "research.task",
            "payload": {"api_key": "must-not-persist"},
            "depends_on": [],
        }]})

    app = build_background_application(
        service,
        team=TeamDefinition("research-team", "Research team", ("research-worker",)),
        plan_generator=unsafe_plan,
        planning_database_path=str(tmp_path / "plans.sqlite3"),
    )
    from continuous_planning import PlanningError
    with pytest.raises(PlanningError, match="credential-like"):
        app.submit_goal("safe-goal", "Do work")
    assert app.list_goals() == []
