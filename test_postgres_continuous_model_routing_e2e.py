"""PostgreSQL end-to-end proof for continuous planning and governed model routing.

The test uses an isolated schema and a fake gateway: it exercises the real
PostgreSQL queue, planner, worker dispatcher, provider allowlist, and trusted
task-scoped approval without making any network or paid-model calls.
"""
from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from ai_task_protocol import TaskRequest
from agent_team_manager import AgentTeamManager, TeamDefinition, TeamPlanStep
from continuous_planning import ContinuousPlanningEngine
from postgres_task_queue import PostgreSQLTaskQueue
from provider_approval import TrustedProviderApproval
from provider_registry import ProviderRegistry
from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry
from worker_service import WorkerService, create_model_worker_handler


DATABASE_URL = os.getenv("GEOLINK_TEST_POSTGRES_URL", "").strip()
pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="GEOLINK_TEST_POSTGRES_URL is not configured",
)


def test_postgres_continuous_plan_reaches_approved_free_model_worker() -> None:
    parsed = make_url(DATABASE_URL)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    schema = "geolink_model_route_" + uuid.uuid4().hex[:12]
    admin = create_engine(parsed, future=True)
    queue = engine = service = None
    try:
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        query = dict(parsed.query)
        query["options"] = f"-csearch_path={schema}"
        scoped_url = parsed.set(query=query).render_as_string(hide_password=False)

        queue = PostgreSQLTaskQueue(scoped_url, initialize=True)
        workers = WorkerRegistry()

        class FakeGateway:
            def __init__(self) -> None:
                self.calls: list[dict[str, object]] = []

            def generate(self, **kwargs):
                self.calls.append(kwargs)
                return {
                    "ok": True,
                    "text": "PostgreSQL-routed model task completed",
                    "provider": "openrouter",
                    "model": kwargs["model_name"],
                    "is_mock": False,
                }

        gateway = FakeGateway()
        definition = WorkerDefinition(
            "openrouter-specialist",
            "OpenRouter specialist",
            "researcher",
            ("ai.task",),
            ("free-model-routing",),
            "openrouter",
        )

        def approval_resolver(request: TaskRequest) -> TrustedProviderApproval:
            return TrustedProviderApproval(
                "approval-" + request.task_id,
                request.task_id,
                "trusted-policy-service",
                frozenset({"openrouter"}),
                False,
                allowed_models=frozenset({"openai/gpt-oss-20b:free"}),
                allow_free_calls=True,
            )

        handler = create_model_worker_handler(
            definition,
            gateway=gateway,
            provider_registry=ProviderRegistry(
                environ={"OPENROUTER_API_KEY": "configured-test-only"}
            ),
            trusted_approval_resolver=approval_resolver,
        )
        workers.register(definition, handler)
        manager = AgentTeamManager(workers, queue)
        manager.register_team(
            TeamDefinition(
                "research-team",
                "Research team",
                ("openrouter-specialist",),
            )
        )
        engine = ContinuousPlanningEngine(
            manager,
            database_url=scoped_url,
            planner_owner_id="postgres-model-routing-test",
            planner_lease_name="postgres-model-routing-test",
        )

        request = TaskRequest(
            task_id="postgres-model-route-" + uuid.uuid4().hex[:12],
            task_type="ai.task",
            objective="Execute a task through the approved free model worker",
            preferred_provider="openrouter",
            model_name="openai/gpt-oss-20b:free",
            idempotency_key="postgres-model-route-" + uuid.uuid4().hex,
        )

        def builder(objective, context):
            return (
                TeamPlanStep(
                    "research_step",
                    "openrouter-specialist",
                    "ai.task",
                    {"task_request": request.to_dict()},
                ),
            )

        goal_id = "goal-postgres-model-" + uuid.uuid4().hex[:12]
        created = engine.create_goal(
            goal_id,
            "Complete one PostgreSQL-backed model-routed task",
            "research-team",
            builder,
        )
        assert created["status"] == "queued"
        assert created["steps"][0]["status"] == "queued"

        service = WorkerService(
            WorkerDispatcher(queue, workers),
            "postgres-model-routing-worker",
            idle_poll_seconds=0.01,
        )
        stats = service.run_forever(max_tasks=1)
        assert stats["jobs_completed"] == 1
        assert stats["jobs_failed"] == 0
        assert len(gateway.calls) == 1
        assert gateway.calls[0]["provider"] == "openrouter"
        assert gateway.calls[0]["model_name"] == "openai/gpt-oss-20b:free"

        advanced = engine.advance(goal_id, builder)
        assert advanced["status"] == "completed"
        assert advanced["steps"][0]["status"] == "completed"
    finally:
        if service is not None:
            service.close()
        if engine is not None:
            engine.close()
        if queue is not None:
            queue.close()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def test_postgres_planner_replans_failed_step_with_new_idempotent_task() -> None:
    parsed = make_url(DATABASE_URL)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    schema = "geolink_replan_" + uuid.uuid4().hex[:12]
    admin = create_engine(parsed, future=True)
    queue = engine = service = None
    try:
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        query = dict(parsed.query)
        query["options"] = f"-csearch_path={schema}"
        scoped_url = parsed.set(query=query).render_as_string(hide_password=False)

        queue = PostgreSQLTaskQueue(scoped_url, initialize=True)
        workers = WorkerRegistry()
        calls = {"count": 0}

        class PermanentTestFailure(RuntimeError):
            retryable = False

        def handler(payload, context):
            calls["count"] += 1
            if calls["count"] == 1:
                raise PermanentTestFailure("intentional first-attempt failure")
            return {"status": "completed", "summary": "replanned task completed"}

        definition = WorkerDefinition(
            "recovery-specialist",
            "Recovery specialist",
            "researcher",
            ("ai.task",),
            ("durable-replanning",),
            "mock",
        )
        workers.register(definition, handler)
        manager = AgentTeamManager(workers, queue)
        manager.register_team(
            TeamDefinition(
                "recovery-team",
                "Recovery team",
                ("recovery-specialist",),
            )
        )

        goal_id = "goal-postgres-replan-" + uuid.uuid4().hex[:10]

        def builder(objective, context):
            revision = int(context.get("revision", 1))
            task_id = f"{goal_id}-r{revision}-execute"
            request = TaskRequest(
                task_id=task_id,
                task_type="ai.task",
                objective=(
                    f"Retry after a verified previous failure: {objective}"
                    if revision > 1 else objective
                ),
                preferred_provider="mock",
                idempotency_key=task_id,
            )
            return (
                TeamPlanStep(
                    "execute",
                    "recovery-specialist",
                    "ai.task",
                    {"task_request": request.to_dict()},
                ),
            )

        engine = ContinuousPlanningEngine(
            manager,
            database_url=scoped_url,
            planner_owner_id="postgres-replan-test",
            planner_lease_name="postgres-replan-test",
        )
        initial = engine.create_goal(
            goal_id,
            "Recover a failed step through a new durable plan revision",
            "recovery-team",
            builder,
        )
        assert initial["revision"] == 1
        assert initial["status"] == "queued"

        service = WorkerService(
            WorkerDispatcher(queue, workers),
            "postgres-replan-worker",
            idle_poll_seconds=0.01,
        )
        first_run = service.run_forever(max_tasks=1)
        assert first_run["jobs_failed"] == 1
        failed_state = engine.get_goal(goal_id)
        assert failed_state["status"] == "blocked"
        assert failed_state["steps"][0]["status"] == "failed"

        replanned = engine.advance(goal_id, builder)
        assert replanned["revision"] == 2
        assert replanned["status"] == "queued"
        assert replanned["steps"][0]["status"] == "queued"

        second_run = service.run_forever(max_tasks=1)
        assert second_run["jobs_completed"] == 1
        completed = engine.advance(goal_id, builder)
        assert completed["revision"] == 2
        assert completed["status"] == "completed"
        assert completed["steps"][0]["status"] == "completed"
        assert calls["count"] == 2

        jobs = queue.list_jobs(limit=10)
        assert len(jobs) == 2
        assert sorted(job["status"] for job in jobs) == ["completed", "failed"]
        assert len({job["idempotency_key"] for job in jobs}) == 2
    finally:
        if service is not None:
            service.close()
        if engine is not None:
            engine.close()
        if queue is not None:
            queue.close()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()
