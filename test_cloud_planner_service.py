import pytest

from cloud_planner_service import (
    build_goal_steps, encode_goal, normalize_postgres_database_url,
    resolve_specialist_task_type,
)


def test_cloud_planner_normalizes_postgres_provider_urls_for_psycopg():
    assert normalize_postgres_database_url(
        "postgres://user:pass@db.example:5432/geolink"
    ) == "postgresql+psycopg://user:pass@db.example:5432/geolink"
    assert normalize_postgres_database_url(
        "postgresql://user:pass@db.example:5432/geolink"
    ) == "postgresql+psycopg://user:pass@db.example:5432/geolink"
    assert normalize_postgres_database_url(
        "postgresql+psycopg://user:pass@db.example:5432/geolink"
    ) == "postgresql+psycopg://user:pass@db.example:5432/geolink"


def test_cloud_planner_rejects_non_postgres_database_url():
    with pytest.raises(ValueError, match="PostgreSQL scheme"):
        normalize_postgres_database_url("sqlite:///local.db")



def test_planner_training_cycle_emits_run_scoped_local_evidence(monkeypatch, capsys):
    import institutional_learning
    from cloud_planner_service import run_institutional_training_cycle_for_planner

    observed = {}

    def fake_training_cycle(*, cycle_id):
        observed["cycle_id"] = cycle_id
        return {"cycle_id": cycle_id, "status": "passed", "drills_total": 6}

    monkeypatch.setattr(
        institutional_learning, "run_institutional_training_cycle", fake_training_cycle
    )
    monkeypatch.setenv("GITHUB_RUN_ID", "run-123")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")

    report = run_institutional_training_cycle_for_planner(3)

    assert observed["cycle_id"] == "planner-run-123-2-3"
    assert report["status"] == "passed"
    output = capsys.readouterr().out
    assert '"event": "institutional_training_cycle"' in output
    assert '"cycle_id": "planner-run-123-2-3"' in output


@pytest.mark.parametrize("cycle_number", [0, -1, True, "1"])
def test_planner_training_cycle_rejects_invalid_cycle_number(cycle_number):
    from cloud_planner_service import run_institutional_training_cycle_for_planner

    with pytest.raises(ValueError, match="cycle_number"):
        run_institutional_training_cycle_for_planner(cycle_number)


def test_cloud_planner_builds_stable_sequential_task_dag():
    encoded = encode_goal(
        "goal_cloud_01",
        "Prepare and verify a technical report",
        ["Collect source material", "Analyze the material", "Write and verify the report"],
    )
    first = build_goal_steps(encoded, {"revision": 1})
    retry = build_goal_steps(encoded, {
        "revision": 2,
        "verified_completed_step_ids": ["step_01"],
        "replan_reason": "worker retry",
    })

    assert [step.step_id for step in first] == ["step_01", "step_02", "step_03"]
    assert [step.depends_on for step in first] == [(), ("step_01",), ("step_02",)]
    assert first[0].payload == retry[0].payload
    assert first[1].payload == retry[1].payload
    assert first[0].payload["task_request"]["preferred_provider"] is None
    assert first[0].task_type == "ai.task"


def test_replan_migrates_legacy_task_routes_to_generic_unapproved_namespace(monkeypatch):
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "none")
    encoded = encode_goal("goal_legacy_route", "Recover a durable service", ["Analyze", "Recover"])
    original = build_goal_steps(encoded, {"revision": 1})
    previous = [
        {"step_id": step.step_id, "worker_id": step.worker_id, "task_type": step.task_type,
         "payload": step.payload, "depends_on": list(step.depends_on),
         "status": ["completed", "failed"][index]}
        for index, step in enumerate(original)
    ]

    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "postgresql")
    revised = build_goal_steps(encoded, {
        "revision": 2, "replan_reason": "worker recovery", "previous_steps": previous,
    })

    assert [step.task_type for step in revised] == [
        "ai.task", "ai.task",
    ]
    assert all(
        step.payload["task_request"]["task_type"] == step.task_type
        for step in revised
    )
    assert revised[0].payload["task_request"]["task_id"] == original[0].payload["task_request"]["task_id"]
    assert revised[1].payload["task_request"]["task_id"] != original[1].payload["task_request"]["task_id"]


def test_cloud_planner_defaults_to_one_task_when_no_steps_are_supplied():
    encoded = encode_goal("goal_cloud_02", "Do one bounded task", ["Do one bounded task"])
    plan = build_goal_steps(encoded, {"revision": 1})
    assert len(plan) == 1
    assert plan[0].depends_on == ()


def test_cloud_planner_rejects_empty_or_excessive_steps():
    with pytest.raises(ValueError, match="1-20"):
        encode_goal("goal_cloud_03", "A goal", [])
    with pytest.raises(ValueError, match="1-20"):
        encode_goal("goal_cloud_03", "A goal", ["step"] * 21)


def test_cloud_planner_rejects_oversized_step():
    with pytest.raises(ValueError, match="1-1000"):
        encode_goal("goal_cloud_04", "A goal", ["y" * 2000])


def test_cloud_planner_rejects_oversized_persisted_goal():
    with pytest.raises(ValueError, match="limit"):
        encode_goal("goal_cloud_05", "x" * 2000, ["y" * 1000, "z" * 1000])


@pytest.mark.skipif(
    not __import__("os").getenv("GEOLINK_TEST_POSTGRES_URL"),
    reason="GEOLINK_TEST_POSTGRES_URL is not configured",
)
def test_postgres_cloud_planner_dispatches_and_advances_a_multistep_goal(monkeypatch):
    import os
    import uuid

    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    from cloud_planner_service import build_runtime
    from planning_service import PlanningService

    parsed = make_url(os.environ["GEOLINK_TEST_POSTGRES_URL"])
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    schema = "geolink_cloud_planner_" + uuid.uuid4().hex[:12]
    admin = create_engine(parsed, future=True)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query).render_as_string(hide_password=False)
    # Test owns an isolated schema: provision it explicitly now that runtime is read-only.
    from postgres_task_queue import PostgreSQLTaskQueue
    schema_queue = PostgreSQLTaskQueue(scoped_url, initialize=True)
    schema_queue.close()
    monkeypatch.setenv("GEOLINK_DATABASE_URL", scoped_url)
    queue = engine = None
    try:
        queue, engine = build_runtime()
        goal_id = "goal_cloud_integration"
        encoded = encode_goal(
            goal_id, "Create a verified multi-step deliverable",
            ["Prepare the source summary", "Check and finalize the deliverable"],
        )
        created = engine.create_goal(goal_id, encoded, "cloud_team", build_goal_steps)
        assert created["status"] == "queued"
        assert created["steps"][0]["status"] == "queued"
        first = queue.claim_next("integration-worker-a", task_types=("ai.task",))
        assert first is not None
        queue.complete(first["id"], "integration-worker-a", {"summary": "first complete"},
                       lease_token=first["lease_token"])

        planner = PlanningService(engine, build_goal_steps, interval_seconds=1)
        first_cycle = planner.run_forever(max_cycles=1)
        assert first_cycle["errors"] == 0
        advanced = engine.get_goal(goal_id)
        assert advanced["steps"][0]["status"] == "completed"
        assert advanced["steps"][1]["status"] == "queued"

        second = queue.claim_next("integration-worker-b", task_types=("ai.task",))
        assert second is not None
        queue.complete(second["id"], "integration-worker-b", {"summary": "second complete"},
                       lease_token=second["lease_token"])
        second_cycle = planner.run_forever(max_cycles=1)
        assert second_cycle["errors"] == 0
        assert engine.get_goal(goal_id)["status"] == "completed"
        planner.close()
    finally:
        if engine is not None:
            engine.close()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_goal_decomposer_builds_three_bounded_steps_when_no_explicit_steps():
    from cloud_planner_service import decompose_goal
    steps = decompose_goal("Build a reliable cloud runtime")
    assert len(steps) == 3
    assert all(1 <= len(item) <= 1000 for item in steps)
    assert "Build a reliable cloud runtime" in steps[0]
    encoded = encode_goal("goal_auto_01", "Build a reliable cloud runtime", None)
    assert len(build_goal_steps(encoded, {"revision": 1})) == 3


def test_replan_reissues_only_failed_and_blocked_tasks_and_preserves_completed_payload():
    encoded = encode_goal("goal_replan_01", "Build a verified service", ["Analyze", "Implement", "Verify"])
    original = build_goal_steps(encoded, {"revision": 1})
    previous = [
        {"step_id": step.step_id, "worker_id": step.worker_id, "task_type": step.task_type,
         "payload": step.payload, "depends_on": list(step.depends_on),
         "status": ["completed", "failed", "blocked"][i]}
        for i, step in enumerate(original)
    ]
    revised = build_goal_steps(encoded, {
        "revision": 2, "replan_reason": "worker timeout", "previous_steps": previous,
    })
    assert revised[0].payload == original[0].payload
    assert revised[1].payload["task_request"]["task_id"] != original[1].payload["task_request"]["task_id"]
    assert "worker timeout" in revised[1].payload["task_request"]["objective"]
    assert revised[2].payload["task_request"]["task_id"] != original[2].payload["task_request"]["task_id"]


def test_goal_request_processor_creates_goal_and_completes_queue_lease():
    from cloud_planner_service import process_goal_requests
    from continuous_planning import PlanningError

    class Queue:
        def __init__(self):
            self.claimed = False
            self.completed = []
            self.failed = []
        def claim_next(self, worker_id, *, lease_seconds, task_types):
            assert task_types == ("planner.goal.request",)
            if self.claimed:
                return None
            self.claimed = True
            return {"id":"request-1","lease_token":"lease-1",
                    "payload":{"goal_id":"goal-request-1","objective":"Create a durable service"}}
        def complete(self, job_id, worker_id, result, *, lease_token):
            self.completed.append((job_id,worker_id,result,lease_token))
        def fail(self, *args, **kwargs):
            self.failed.append((args,kwargs))

    class Engine:
        def __init__(self): self.created=[]
        def get_goal(self, goal_id): raise PlanningError("goal was not found")
        def create_goal(self, goal_id, encoded, team_id, builder):
            self.created.append((goal_id, encoded, team_id, builder))
            return {"goal_id":goal_id,"status":"queued","revision":1,"steps":[1,2,3]}

    queue, engine = Queue(), Engine()
    result = process_goal_requests(queue, engine, worker_id="planner-test")
    assert result == {"claimed":1,"created":1,"failed":0}
    assert len(engine.created) == 1
    assert queue.completed[0][0] == "request-1"
    assert queue.completed[0][3] == "lease-1"
    assert queue.completed[0][2]["step_count"] == 3
    assert queue.failed == []


def test_goal_request_processor_recovers_existing_goal_without_recent_list_scan():
    from cloud_planner_service import process_goal_requests

    original_objective = "Create a durable service"
    existing = {
        "goal_id": "goal-already-persisted",
        "objective": encode_goal("goal-already-persisted", original_objective, ["Prepare", "Verify"]),
        "status": "queued",
        "revision": 1,
        "steps": [{"step_id": "step_01"}, {"step_id": "step_02"}],
    }

    class Queue:
        def __init__(self): self.claimed = False; self.completed = []; self.failed = []
        def claim_next(self, worker_id, *, lease_seconds, task_types):
            if self.claimed: return None
            self.claimed = True
            return {"id": "request-replayed", "lease_token": "lease-replayed",
                    "payload": {"goal_id": existing["goal_id"], "objective": original_objective}}
        def complete(self, job_id, worker_id, result, *, lease_token):
            self.completed.append((job_id, result, lease_token))
        def fail(self, *args, **kwargs): self.failed.append((args, kwargs))

    class Engine:
        def __init__(self): self.created = []
        def get_goal(self, goal_id):
            assert goal_id == existing["goal_id"]
            return dict(existing)
        def list_goals(self, **kwargs):
            raise AssertionError("recovery must not depend on the bounded recent-goals page")
        def create_goal(self, *args, **kwargs):
            self.created.append((args, kwargs))
            raise AssertionError("an already-persisted goal must not be recreated")

    queue, engine = Queue(), Engine()
    result = process_goal_requests(queue, engine, worker_id="planner-recovery-test")
    assert result == {"claimed": 1, "created": 1, "failed": 0}
    assert engine.created == []
    assert queue.completed[0][0] == "request-replayed"
    assert queue.completed[0][1]["goal_id"] == existing["goal_id"]
    assert queue.completed[0][1]["step_count"] == 2
    assert queue.failed == []


def test_goal_request_processor_does_not_treat_planning_store_errors_as_missing_goal():
    from cloud_planner_service import process_goal_requests
    from continuous_planning import PlanningError

    class Queue:
        def __init__(self): self.claimed = False; self.failed = []
        def claim_next(self, *args, **kwargs):
            if self.claimed: return None
            self.claimed = True
            return {"id": "request-store-error", "lease_token": "lease-store-error",
                    "payload": {"goal_id": "goal-store-error", "objective": "Create a durable service"}}
        def complete(self, *args, **kwargs): raise AssertionError("store errors must not complete")
        def fail(self, *args, **kwargs): self.failed.append((args, kwargs))

    class Engine:
        def get_goal(self, goal_id): raise PlanningError("active plan revision is missing")

    queue = Queue()
    result = process_goal_requests(queue, Engine(), worker_id="planner-recovery-test")
    assert result == {"claimed": 1, "created": 0, "failed": 1}
    assert queue.failed[0][1]["retryable"] is True


def test_goal_request_processor_fails_invalid_payload_without_retry():
    from cloud_planner_service import process_goal_requests
    class Queue:
        def __init__(self): self.failed=[]
        def claim_next(self,*args,**kwargs):
            if hasattr(self,"done"): return None
            self.done=True
            return {"id":"request-2","lease_token":"lease-2","payload":{"goal_id":"","objective":"bad"}}
        def complete(self,*args,**kwargs): raise AssertionError("invalid request must not complete")
        def fail(self,*args,**kwargs): self.failed.append((args,kwargs))
    class Engine:
        def list_goals(self,**kwargs): return []
    queue=Queue()
    result=process_goal_requests(queue,Engine(),worker_id="planner-test")
    assert result == {"claimed":1,"created":0,"failed":1}
    assert queue.failed[0][1]["retryable"] is False


def test_free_model_planner_builds_valid_dependency_dag_without_tools():
    import json
    from types import SimpleNamespace
    from cloud_planner_service import select_goal_plan, encode_goal, build_goal_steps
    from cloud_planner_service import OPENROUTER_FREE_PREFIX

    model_plan = {"steps":[
        {"id":"research","objective":"Research requirements","depends_on":[]},
        {"id":"implement","objective":"Implement the agreed design","depends_on":["research"]},
        {"id":"verify","objective":"Verify the implementation","depends_on":["implement"]},
    ]}
    class FakeGateway:
        def generate_agent_step(self, messages, tools, mode):
            assert [message.role for message in messages] == ["system", "user"]
            assert tools == ()
            assert mode == "تخطيط ومهام طويلة"
            return SimpleNamespace(content=json.dumps(model_plan), tool_calls=())
    def factory(selection, *, environ):
        assert selection == OPENROUTER_FREE_PREFIX + "vendor/model:free"
        return FakeGateway()

    steps, strategy = select_goal_plan(
        "Build a verified service",
        environ={"GEOLINK_PLANNER_MODEL":OPENROUTER_FREE_PREFIX+"vendor/model:free"},
        gateway_factory=factory,
    )
    assert strategy == "openrouter_free"
    encoded = encode_goal("goal_model_01", "Build a verified service", steps, planner_strategy=strategy)
    plan = build_goal_steps(encoded, {"revision":1})
    assert [step.step_id for step in plan] == ["research","implement","verify"]
    assert [step.depends_on for step in plan] == [(),("research",),("implement",)]
    assert all(step.payload["task_request"]["metadata"]["planner_strategy"] == "openrouter_free" for step in plan)


def test_planner_rejects_paid_model_selection_and_falls_back_without_calling_factory():
    from cloud_planner_service import select_goal_plan
    called = []
    def forbidden_factory(*args, **kwargs):
        called.append(True)
        raise AssertionError("paid planner provider must never be invoked")
    steps, strategy = select_goal_plan(
        "Build a verified service",
        environ={"GEOLINK_PLANNER_MODEL":"مدفوع بموافقة وميزانية — openai:gpt-test"},
        gateway_factory=forbidden_factory,
    )
    assert strategy == "deterministic"
    assert len(steps) == 3
    assert called == []


def test_invalid_free_model_plan_falls_back_to_deterministic_plan():
    from types import SimpleNamespace
    from cloud_planner_service import select_goal_plan
    from cloud_planner_service import OPENROUTER_FREE_PREFIX
    class FakeGateway:
        def generate_agent_step(self, *args, **kwargs):
            return SimpleNamespace(
                content='{"steps":[{"id":"later","objective":"Bad dependency","depends_on":["missing"]}]}',
                tool_calls=(),
            )
    steps, strategy = select_goal_plan(
        "Build a verified service",
        environ={"GEOLINK_PLANNER_MODEL":OPENROUTER_FREE_PREFIX+"vendor/model:free"},
        gateway_factory=lambda *args, **kwargs: FakeGateway(),
    )
    assert strategy == "deterministic_fallback"
    assert len(steps) == 3


def test_goal_dag_rejects_forward_or_unknown_dependencies():
    from cloud_planner_service import encode_goal
    with pytest.raises(ValueError, match="earlier steps"):
        encode_goal("goal_dag_bad", "Bad DAG", [
            {"id":"first","objective":"First","depends_on":["second"]},
            {"id":"second","objective":"Second","depends_on":[]},
        ])


def test_oversized_free_model_plan_falls_back_before_persistence():
    import json
    from types import SimpleNamespace
    from cloud_planner_service import select_goal_plan
    from cloud_planner_service import OPENROUTER_FREE_PREFIX
    oversized = {"steps":[
        {"id":f"step{i}","objective":"x"*900,"depends_on":[]} for i in range(1,6)
    ]}
    class FakeGateway:
        def generate_agent_step(self,*args,**kwargs):
            return SimpleNamespace(content=json.dumps(oversized),tool_calls=())
    steps,strategy=select_goal_plan(
        "Build a verified service",
        environ={"GEOLINK_PLANNER_MODEL":OPENROUTER_FREE_PREFIX+"vendor/model:free"},
        gateway_factory=lambda *args,**kwargs:FakeGateway(),
    )
    assert strategy == "deterministic_fallback"
    assert len(steps) == 3


def test_goal_intake_failure_is_surfaced_to_planner_health():
    from cloud_planner_service import process_goal_intake_or_raise

    class Queue:
        def claim_next(self, *args, **kwargs):
            return None
    class Engine:
        pass

    class FailedQueue(Queue):
        def claim_next(self, *args, **kwargs):
            return {"id": "goal-request", "lease_token": "lease", "payload": {}}
        def fail(self, *args, **kwargs):
            self.failed = True
        def complete(self, *args, **kwargs):
            raise AssertionError("invalid goal requests must not complete")

    queue = FailedQueue()
    with pytest.raises(RuntimeError, match="failed intake"):
        process_goal_intake_or_raise(queue, Engine(), limit=1)
    assert queue.failed is True


def test_planner_cli_returns_nonzero_when_a_cycle_reports_errors(monkeypatch):
    import cloud_planner_service as planner

    class Queue:
        def close(self):
            pass

    class Service:
        def __init__(self, *args, **kwargs):
            pass
        def request_stop(self):
            pass
        def run_forever(self, *, max_cycles=None):
            return {"status": "stopped", "cycles": 1, "errors": 1}
        def close(self):
            pass

    monkeypatch.setattr(planner, "build_runtime", lambda: (Queue(), object()))
    monkeypatch.setattr(planner, "PlanningService", Service)
    monkeypatch.setattr(planner.signal, "signal", lambda *args: None)
    assert planner.main(["run", "--max-cycles", "1"]) == 1



def test_goal_intake_recovers_existing_sqlite_goal_after_queue_ack_crash(tmp_path):
    from agent_team_manager import AgentTeamManager, TeamDefinition
    from continuous_planning import ContinuousPlanningEngine
    from cloud_planner_service import process_goal_requests
    from task_queue import SQLiteTaskQueue
    from worker_runtime import WorkerDefinition, WorkerRegistry

    queue = SQLiteTaskQueue(str(tmp_path / "replay-queue.sqlite3"))
    workers = WorkerRegistry()
    workers.register(
        WorkerDefinition(
            "cloud_model_worker", "Cloud model worker", "general",
            ("ai.task",), capabilities=("durable-background-task",),
            model_provider="mock",
        ),
        lambda payload, context: {"ok": True},
    )
    manager = AgentTeamManager(workers, queue)
    manager.register_team(TeamDefinition("cloud_team", "Cloud team", ("cloud_model_worker",)))
    engine = ContinuousPlanningEngine(manager, str(tmp_path / "replay-plans.sqlite3"))

    goal_id = "goal_replay_existing"
    objective = "Build a durable service and verify it"
    encoded = encode_goal(goal_id, objective, ["Build the service", "Verify the service"])
    original = engine.create_goal(goal_id, encoded, "cloud_team", build_goal_steps)
    assert original["status"] == "queued"

    request = queue.enqueue(
        "planner.goal.request",
        {"goal_id": goal_id, "objective": objective},
        idempotency_key="chat-goal-replay-existing",
        max_attempts=3,
    )["job"]
    result = process_goal_requests(queue, engine, worker_id="planner-replay-test")

    assert result == {"claimed": 1, "created": 1, "failed": 0}
    assert engine.get_goal(goal_id)["objective"] == encoded
    assert queue.get(request["id"])["status"] == "completed"
    assert len([job for job in queue.list_jobs() if job["task_type"] == "ai.task"]) == 1
    engine.close()


def test_free_model_planner_uses_direct_openrouter_gateway_when_no_factory(monkeypatch):
    import json
    import model_gateway
    from cloud_planner_service import select_goal_plan

    calls = []
    model_plan = {"steps": [
        {"id": "research", "objective": "Research requirements", "depends_on": []},
        {"id": "verify", "objective": "Verify the result", "depends_on": ["research"]},
    ]}

    class FakeModelGateway:
        def generate(self, **kwargs):
            calls.append(kwargs)
            return {
                "ok": True,
                "is_mock": False,
                "provider": "openrouter",
                "model": kwargs["model_name"],
                "text": json.dumps(model_plan),
            }

    monkeypatch.setattr(model_gateway, "ModelGateway", FakeModelGateway)
    steps, strategy = select_goal_plan(
        "Build a verified service",
        environ={
            "GEOLINK_PLANNER_MODEL": "openrouter/vendor/model:free",
            "OPENROUTER_API_KEY": "configured-test-only",
        },
    )

    assert strategy == "openrouter_free"
    assert [item["id"] for item in steps] == ["research", "verify"]
    assert calls == [{
        "prompt": calls[0]["prompt"],
        "system_prompt": "You are a cautious project planner. Output strict JSON only.",
        "provider": "openrouter",
        "api_key": "configured-test-only",
        "model_name": "vendor/model:free",
        "temperature": 0.1,
        "timeout": 25.0,
        "max_retries": 1,
    }]
    assert "Do not assign workers" in calls[0]["prompt"]


def test_free_model_planner_falls_back_when_openrouter_is_unavailable(monkeypatch):
    import model_gateway
    from cloud_planner_service import select_goal_plan

    calls = []

    class FakeModelGateway:
        def generate(self, **kwargs):
            calls.append(kwargs)
            return {"ok": False, "is_mock": False, "retryable": False}

    monkeypatch.setattr(model_gateway, "ModelGateway", FakeModelGateway)
    steps, strategy = select_goal_plan(
        "Build a verified service",
        environ={
            "GEOLINK_PLANNER_MODEL": "openrouter/vendor/model:free",
            "OPENROUTER_API_KEY": "",
        },
    )

    assert strategy == "deterministic_fallback"
    assert len(steps) == 3
    assert calls[0]["provider"] == "openrouter"
    assert calls[0]["api_key"] is None
    assert calls[0]["max_retries"] == 1


def test_institutional_mission_routes_workstreams_to_distinct_specialist_workers():
    from cloud_planner_service import build_goal_steps, encode_goal
    from scripts.submit_institutional_mission import MISSION_OBJECTIVE
    from agent_capability_framework import SkillRegistry

    encoded = encode_goal("geolink-institution-test", MISSION_OBJECTIVE)
    plan = build_goal_steps(encoded, {"revision": 1})
    assert len(plan) >= 8
    assert any(step.worker_id == "research_worker" and step.task_type == "ai.task.research" for step in plan)
    assert any(step.worker_id == "coding_worker" and step.task_type == "ai.task.coding" for step in plan)
    assert any(step.worker_id == "operations_worker" and step.task_type == "ai.task.operations" for step in plan)
    assert any(step.worker_id == "security_worker" and step.task_type == "ai.task.security" for step in plan)
    registered = {skill["worker_id"] for skill in SkillRegistry().list_skills()}
    assert {step.worker_id for step in plan if step.worker_id != "cloud_model_worker"}.issubset(registered)


def test_institutional_planner_keeps_tasks_unapproved_until_explicit_grant(monkeypatch):
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "postgresql")
    encoded = encode_goal(
        "geolink-institution-protocol-research",
        "Research current agent protocol standards",
        [{
            "id": "step_01",
            "objective": "Research current agent protocol standards",
            "depends_on": [],
        }],
    )
    plan = build_goal_steps(encoded, {"revision": 1})
    assert plan[0].task_type == "ai.task.research"
    assert plan[0].payload["task_request"]["task_type"] == plan[0].task_type


def test_cloud_planner_uses_unprefixed_routes_without_provider_approval(monkeypatch):
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "none")
    encoded = encode_goal(
        "geolink-institution-protocol-research",
        "Research current agent protocol standards",
        [{
            "id": "step_01",
            "objective": "Research current agent protocol standards",
            "depends_on": [],
        }],
    )
    plan = build_goal_steps(encoded, {"revision": 1})
    assert plan[0].task_type == "ai.task.research"


def test_specialist_task_type_resolver_fails_closed_for_unknown_approval_backend():
    with pytest.raises(ValueError, match="must be none or postgresql"):
        resolve_specialist_task_type(
            "ai.task.research",
            environ={"GEOLINK_PROVIDER_APPROVAL_BACKEND": "custom"},
        )

def test_specialist_task_type_uses_plain_namespace_without_postgres_approval_backend():
    from cloud_planner_service import resolve_specialist_task_type

    assert resolve_specialist_task_type(
        "ai.task.model_intelligence", environ={"GEOLINK_PROVIDER_APPROVAL_BACKEND": "none"}
    ) == "ai.task.model_intelligence"


def test_specialist_task_type_keeps_generic_route_until_task_scoped_approval():
    from cloud_planner_service import resolve_specialist_task_type

    assert resolve_specialist_task_type(
        "ai.task.model_intelligence",
        environ={"GEOLINK_PROVIDER_APPROVAL_BACKEND": "postgresql"},
    ) == "ai.task.model_intelligence"


def test_specialist_task_type_canonicalizes_nested_legacy_approval_routes():
    env = {"GEOLINK_PROVIDER_APPROVAL_BACKEND": "postgresql"}
    assert resolve_specialist_task_type(
        "ai.task.approved.openrouter.ai.task.reasoning", environ=env,
    ) == "ai.task.reasoning"
    assert resolve_specialist_task_type(
        "ai.task.approved.openrouter.reasoning", environ=env,
    ) == "ai.task.reasoning"
    assert resolve_specialist_task_type(
        "ai.task.reasoning", environ=env,
    ) == "ai.task.reasoning"


def test_specialist_task_type_rejects_incomplete_nested_approval_route():
    with pytest.raises(ValueError, match="not canonicalizable"):
        resolve_specialist_task_type(
            "ai.task.approved.openrouter.ai.task",
            environ={"GEOLINK_PROVIDER_APPROVAL_BACKEND": "postgresql"},
        )


def test_replan_canonicalizes_nested_legacy_route_and_preserves_completed_payload(monkeypatch):
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "postgresql")
    encoded = encode_goal(
        "geolink-institution-legacy-nested-route",
        "Recover a specialist workstream",
        [{"id": "research", "objective": "Research approved agent protocols", "depends_on": []}],
    )
    original = build_goal_steps(encoded, {"revision": 1})
    step = original[0]
    legacy_route = "ai.task.approved.openrouter.ai.task.research"
    previous_payload = {
        "task_request": {
            **step.payload["task_request"],
            "task_type": legacy_route,
        }
    }
    previous = [{
        "step_id": step.step_id,
        "worker_id": step.worker_id,
        "task_type": legacy_route,
        "payload": previous_payload,
        "depends_on": list(step.depends_on),
        "status": "completed",
    }]
    revised = build_goal_steps(encoded, {
        "revision": 2, "replan_reason": "route namespace migration",
        "previous_steps": previous,
    })
    assert revised[0].task_type == "ai.task.research"
    assert revised[0].payload["task_request"]["task_type"] == revised[0].task_type
    assert revised[0].payload["task_request"]["task_id"] == step.payload["task_request"]["task_id"]
    assert revised[0].payload["task_request"]["objective"] == step.payload["task_request"]["objective"]


def test_specialist_task_type_fails_closed_for_unknown_approval_backend():
    from cloud_planner_service import resolve_specialist_task_type

    with pytest.raises(ValueError, match="must be none or postgresql"):
        resolve_specialist_task_type(
            "ai.task.research", environ={"GEOLINK_PROVIDER_APPROVAL_BACKEND": "sqlite"}
        )


@pytest.mark.parametrize("task_type", ["", "model_intelligence", "AI.TASK.research", "ai.task."])
def test_specialist_task_type_rejects_invalid_task_namespace(task_type):
    from cloud_planner_service import resolve_specialist_task_type

    with pytest.raises(ValueError, match="ai.task namespace"):
        resolve_specialist_task_type(task_type, environ={"GEOLINK_PROVIDER_APPROVAL_BACKEND": "none"})


def test_cloud_planner_team_registry_matches_postgres_generic_worker_routes(monkeypatch):
    import cloud_planner_service
    from agent_capability_framework import SkillRegistry

    class FakeQueue:
        def enqueue(self, task_type, payload, *, idempotency_key, max_attempts=3):
            return {"created": True, "job": {"task_type": task_type, "payload": payload}}
        def close(self):
            pass

    class FakeEngine:
        def __init__(self, manager, **kwargs):
            self.manager = manager
        def close(self):
            pass

    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "postgresql")
    monkeypatch.setattr(cloud_planner_service, "PostgreSQLTaskQueue", lambda _url, **_kwargs: FakeQueue())
    monkeypatch.setattr(cloud_planner_service, "ContinuousPlanningEngine", FakeEngine)
    queue, engine = cloud_planner_service.build_runtime(
        "postgresql+psycopg://user:pass@localhost/geolink"
    )
    try:
        generic = engine.manager.workers.get(cloud_planner_service.PLANNER_WORKER_ID)
        assert generic is not None
        assert generic.definition.task_types == ("ai.task",)
        for skill in SkillRegistry().list_skills():
            worker = engine.manager.workers.get(skill["worker_id"])
            assert worker is not None
            assert worker.definition.task_types == (
                resolve_specialist_task_type(skill["task_type"], environ={
                    "GEOLINK_PROVIDER_APPROVAL_BACKEND": "postgresql",
                }),
            )
    finally:
        engine.close()
        queue.close()


def test_institutional_goal_honors_explicit_allowlisted_skill_assignment(monkeypatch):
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "postgresql")
    encoded = encode_goal(
        "geolink-institution-executive-routing",
        "A neutral task objective with no routing keywords",
        [{
            "id": "operations_check",
            "objective": "A neutral task objective with no routing keywords",
            "depends_on": [],
            "skill_id": "operations",
        }],
    )
    plan = build_goal_steps(encoded, {"revision": 1})
    assert plan[0].worker_id == "operations_worker"
    assert plan[0].task_type == "ai.task.operations"
    assert plan[0].payload["task_request"]["metadata"]["skill_id"] == "operations"


def test_institutional_goal_rejects_unregistered_explicit_skill_assignment():
    with pytest.raises(ValueError, match="trusted skill registry"):
        encode_goal(
            "geolink-institution-executive-invalid-routing",
            "A neutral task objective",
            [{
                "id": "bad_route",
                "objective": "A neutral task objective",
                "depends_on": [],
                "skill_id": "untrusted_worker",
            }],
        )


def test_generic_planner_tasks_remain_unapproved_until_task_scoped_grant(monkeypatch):
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "postgresql")
    encoded = encode_goal("goal_generic_approved", "Run a general task", ["Run a general task"])
    plan = build_goal_steps(encoded, {"revision": 1})
    assert plan[0].task_type == "ai.task"
    assert plan[0].payload["task_request"]["task_type"] == "ai.task"


def test_goal_request_processor_renews_lease_during_slow_planning(monkeypatch):
    import time
    import cloud_planner_service
    from cloud_planner_service import process_goal_requests
    from continuous_planning import PlanningError

    monkeypatch.setattr(cloud_planner_service, "GOAL_REQUEST_HEARTBEAT_INTERVAL_SECONDS", 0.005)

    class Queue:
        def __init__(self):
            self.claimed = False
            self.heartbeats = 0
            self.completed = []
        def claim_next(self, worker_id, *, lease_seconds, task_types):
            if self.claimed:
                return None
            self.claimed = True
            assert lease_seconds == 90
            return {"id": "slow-request", "lease_token": "lease-slow",
                    "payload": {"goal_id": "slow-goal", "objective": "Build a durable service"}}
        def heartbeat(self, job_id, worker_id, *, lease_seconds, lease_token):
            assert (job_id, worker_id, lease_seconds, lease_token) == (
                "slow-request", "planner-test", 90, "lease-slow"
            )
            self.heartbeats += 1
            return True
        def complete(self, job_id, worker_id, result, *, lease_token):
            self.completed.append((job_id, result, lease_token))
        def fail(self, *args, **kwargs):
            raise AssertionError("successful lease renewal must not fail the request")

    class Engine:
        def get_goal(self, goal_id):
            raise PlanningError("goal was not found")
        def create_goal(self, goal_id, encoded, team_id, builder):
            time.sleep(0.04)
            return {"status": "queued", "revision": 1, "steps": [1]}

    queue = Queue()
    outcome = process_goal_requests(queue, Engine(), worker_id="planner-test")
    assert outcome == {"claimed": 1, "created": 1, "failed": 0}
    assert queue.heartbeats >= 1
    assert len(queue.completed) == 1


def test_goal_request_processor_does_not_ack_or_fail_after_lease_loss(monkeypatch):
    import time
    import cloud_planner_service
    from cloud_planner_service import process_goal_requests
    from continuous_planning import PlanningError

    monkeypatch.setattr(cloud_planner_service, "GOAL_REQUEST_HEARTBEAT_INTERVAL_SECONDS", 0.005)

    class Queue:
        def __init__(self):
            self.claimed = False
            self.completed = []
            self.failed = []
        def claim_next(self, worker_id, *, lease_seconds, task_types):
            if self.claimed:
                return None
            self.claimed = True
            return {"id": "lost-request", "lease_token": "lease-lost",
                    "payload": {"goal_id": "lost-goal", "objective": "Build a durable service"}}
        def heartbeat(self, job_id, worker_id, *, lease_seconds, lease_token):
            return False
        def complete(self, *args, **kwargs):
            self.completed.append(args)
        def fail(self, *args, **kwargs):
            self.failed.append((args, kwargs))

    class Engine:
        def get_goal(self, goal_id):
            raise PlanningError("goal was not found")
        def create_goal(self, goal_id, encoded, team_id, builder):
            time.sleep(0.03)
            return {"status": "queued", "revision": 1, "steps": [1]}

    queue = Queue()
    outcome = process_goal_requests(queue, Engine(), worker_id="planner-test")
    assert outcome == {"claimed": 1, "created": 0, "failed": 1}
    assert queue.completed == []
    assert queue.failed == []


def test_postgres_approval_backend_keeps_replanned_tasks_generic_until_grant(tmp_path, monkeypatch):
    from agent_team_manager import AgentTeamManager, TeamDefinition
    from continuous_planning import ContinuousPlanningEngine
    from task_queue import SQLiteTaskQueue
    from worker_runtime import WorkerDefinition, WorkerRegistry

    queue = SQLiteTaskQueue(str(tmp_path / "queue.sqlite3"))
    plan_path = str(tmp_path / "plans.sqlite3")
    legacy_workers = WorkerRegistry()
    legacy_workers.register(
        WorkerDefinition(
            "cloud_model_worker", "Legacy planner worker", "general",
            ("ai.task",), model_provider="mock",
        ),
        lambda payload, context: {"ok": True},
    )
    legacy_manager = AgentTeamManager(legacy_workers, queue)
    legacy_manager.register_team(
        TeamDefinition("cloud_team", "Cloud team", ("cloud_model_worker",))
    )
    legacy_engine = ContinuousPlanningEngine(legacy_manager, plan_path)
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "none")
    encoded = encode_goal("goal_legacy_route", "Recover a durable service", ["Analyze", "Recover"])
    legacy_engine.create_goal("goal_legacy_route", encoded, "cloud_team", build_goal_steps)

    first = queue.claim_next("legacy-worker", task_types=("ai.task",))
    assert first is not None
    queue.complete(first["id"], "legacy-worker", {"verified": True},
                   lease_token=first["lease_token"])
    legacy_engine.advance("goal_legacy_route", build_goal_steps)
    second = queue.claim_next("legacy-worker")
    assert second is not None
    queue.fail(second["id"], "legacy-worker", "permanent test failure",
               retryable=False, lease_token=second["lease_token"])
    legacy_engine.close()

    approved_workers = WorkerRegistry()
    approved_workers.register(
        WorkerDefinition(
            "cloud_model_worker", "Approved planner worker", "general",
            ("ai.task",), model_provider="mock",
        ),
        lambda payload, context: {"ok": True},
    )
    approved_manager = AgentTeamManager(approved_workers, queue)
    approved_manager.register_team(
        TeamDefinition("cloud_team", "Cloud team", ("cloud_model_worker",))
    )
    approved_engine = ContinuousPlanningEngine(approved_manager, plan_path)
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "postgresql")

    recovered = approved_engine.advance("goal_legacy_route", build_goal_steps)

    assert recovered["revision"] == 2
    assert [step["status"] for step in recovered["steps"]] == ["completed", "queued"]
    queued = queue.get(recovered["steps"][1]["job_id"])
    assert queued["task_type"] == "ai.task"
    assert queued["payload"]["task_request"]["task_type"] == "ai.task"
    approved_engine.close()



@pytest.mark.parametrize("previous_status", ["completed", "failed"])
def test_replan_rebinds_legacy_specialist_worker_to_current_trusted_route(monkeypatch, previous_status):
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "postgresql")
    encoded = encode_goal(
        "geolink-institution-legacy-worker-route",
        "Recover a specialist research workstream",
        [{"id": "research", "objective": "Research trusted agent protocols", "depends_on": [], "skill_id": "research"}],
    )
    original = build_goal_steps(encoded, {"revision": 1})
    step = original[0]
    legacy_payload = {"task_request": dict(step.payload["task_request"])}
    previous = [{
        "step_id": step.step_id,
        "worker_id": "legacy_research_agent",
        "task_type": step.task_type,
        "payload": legacy_payload,
        "depends_on": list(step.depends_on),
        "status": previous_status,
    }]

    revised = build_goal_steps(encoded, {
        "revision": 2,
        "replan_reason": "worker registry migration",
        "previous_steps": previous,
    })

    assert revised[0].worker_id == "research_worker"
    assert revised[0].task_type == "ai.task.research"
    if previous_status == "completed":
        assert revised[0].step_id == step.step_id
        assert revised[0].payload["task_request"]["task_id"] == step.payload["task_request"]["task_id"]
        assert revised[0].payload["task_request"]["objective"] == step.payload["task_request"]["objective"]
    else:
        assert revised[0].payload["task_request"]["task_id"] != step.payload["task_request"]["task_id"]
        assert "worker registry migration" in revised[0].payload["task_request"]["objective"]


def test_replan_rejects_unknown_persisted_worker_route(monkeypatch):
    monkeypatch.setenv("GEOLINK_PROVIDER_APPROVAL_BACKEND", "postgresql")
    encoded = encode_goal(
        "geolink-institution-unknown-worker-route",
        "Recover a stale workstream",
        [{"id": "stale", "objective": "Perform unknown legacy work", "depends_on": []}],
    )
    original = build_goal_steps(encoded, {"revision": 1})
    step = original[0]
    previous = [{
        "step_id": step.step_id,
        "worker_id": "legacy_unknown_agent",
        "task_type": "ai.task.approved.openrouter.unknown_specialist",
        "payload": {"task_request": dict(step.payload["task_request"])},
        "depends_on": [],
        "status": "failed",
    }]
    with pytest.raises(ValueError, match="no trusted worker"):
        build_goal_steps(encoded, {
            "revision": 2, "replan_reason": "unknown route",
            "previous_steps": previous,
        })



def test_specialist_task_type_rejects_unrecognized_approved_namespaces():
    with pytest.raises(ValueError, match="not canonicalizable"):
        resolve_specialist_task_type(
            "ai.task.approved.gemini.research",
            environ={"GEOLINK_PROVIDER_APPROVAL_BACKEND": "postgresql"},
        )
