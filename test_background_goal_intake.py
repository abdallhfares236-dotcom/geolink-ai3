from types import SimpleNamespace
import pytest

from background_task_service import submit_background_goal, recent_background_jobs


class FakePostgresQueue:
    def __init__(self, jobs=None):
        self.engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
        self.jobs = list(jobs or [])
        self.enqueued = []

    def enqueue(self, task_type, payload, *, idempotency_key, max_attempts):
        job = {"id": "queue-job-1", "task_type": task_type, "payload": payload,
               "status": "queued", "created_at": 1, "updated_at": 1,
               "attempts": 0, "result": None, "last_error": None,
               "idempotency_key": idempotency_key}
        self.enqueued.append(job)
        self.jobs.insert(0, job)
        return {"job": job, "deduplicated": False}

    def list_jobs(self, *, limit=100):
        return self.jobs[:limit]


def test_chat_goal_is_queued_for_postgres_planner_without_model_call():
    queue = FakePostgresQueue()
    result = submit_background_goal(
        queue, "Build and verify a cloud service", chat_id="chat-123",
        mode="long", role="coder",
    )
    job = result["job"]
    assert job["task_type"] == "planner.goal.request"
    assert job["payload"]["objective"] == "Build and verify a cloud service"
    assert job["payload"]["chat_id"] == "chat-123"
    assert job["payload"]["goal_id"]
    assert queue.enqueued[0]["idempotency_key"].startswith("chat-goal:")
    assert job["status"] == "queued"


def test_chat_goal_id_always_satisfies_planner_identifier_contract(monkeypatch):
    import background_task_service

    # Exercise the UUID edge case that previously failed only when the first
    # hexadecimal character happened to be numeric.
    monkeypatch.setattr(
        background_task_service, "uuid4",
        lambda: SimpleNamespace(hex="5" * 32),
    )
    queue = FakePostgresQueue()
    result = submit_background_goal(queue, "Build a durable planner", chat_id="chat-123")
    goal_id = result["job"]["payload"]["goal_id"]
    assert goal_id == "chat-" + ("5" * 32)
    assert goal_id[0].islower() and goal_id[0].isalpha()
    assert len(goal_id) <= 64


def test_chat_goal_requires_postgresql_and_rejects_embedded_credentials():
    queue = FakePostgresQueue()
    queue.engine.dialect.name = "sqlite"
    with pytest.raises(ValueError, match="PostgreSQL"):
        submit_background_goal(queue, "A valid goal", chat_id="chat-123")
    queue.engine.dialect.name = "postgresql"
    with pytest.raises(ValueError, match="بيانات اعتماد"):
        submit_background_goal(queue, "Call API_KEY=supersecret", chat_id="chat-123")


def test_recent_jobs_displays_goal_requests_and_regular_tasks_safely():
    queue = FakePostgresQueue([
        {"id":"goal-job","task_type":"planner.goal.request","payload":{"goal_id":"g1","objective":"Plan the service"},
         "status":"queued","created_at":1,"updated_at":1,"attempts":0,"result":None,"last_error":None},
        {"id":"task-job","task_type":"ai.task","payload":{"task_request":{"objective":"Run tests"}},
         "status":"completed","created_at":2,"updated_at":2,"attempts":1,"result":{"summary":"Tests passed"},"last_error":None},
    ])
    rows = recent_background_jobs(queue)
    assert [row["kind"] for row in rows] == ["goal", "task"]
    assert rows[0]["objective"] == "Plan the service"
    assert rows[1]["summary"] == "Tests passed"
