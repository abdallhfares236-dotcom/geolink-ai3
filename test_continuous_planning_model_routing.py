"""End-to-end continuous-plan -> durable queue -> approved model worker integration."""
from ai_task_protocol import TaskRequest
from agent_team_manager import AgentTeamManager, TeamDefinition, TeamPlanStep
from continuous_planning import ContinuousPlanningEngine
from provider_approval import TrustedProviderApproval
from provider_registry import ProviderRegistry
from task_queue import SQLiteTaskQueue
from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry
from worker_service import WorkerService, create_model_worker_handler


def test_continuous_plan_dispatches_task_to_exactly_approved_free_model(tmp_path):
    class FakeGateway:
        def __init__(self):
            self.calls = []
        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "ok": True, "text": "model-routed plan step completed",
                "provider": "openrouter", "model": kwargs["model_name"],
                "is_mock": False,
            }

    gateway = FakeGateway()
    queue = SQLiteTaskQueue(str(tmp_path / "team-model-queue.sqlite3"))
    workers = WorkerRegistry()
    definition = WorkerDefinition(
        "openrouter-specialist", "OpenRouter specialist", "researcher",
        ("ai.task",), ("free-model-routing",), "openrouter",
    )
    approval_resolver = lambda request: TrustedProviderApproval(
        "approval-" + request.task_id, request.task_id, "trusted-policy-service",
        frozenset({"openrouter"}), False,
        allowed_models=frozenset({"openai/gpt-oss-20b:free"}),
        allow_free_calls=True,
    )
    handler = create_model_worker_handler(
        definition, gateway=gateway,
        provider_registry=ProviderRegistry(environ={"OPENROUTER_API_KEY": "configured-test"}),
        trusted_approval_resolver=approval_resolver,
    )
    workers.register(definition, handler)
    manager = AgentTeamManager(workers, queue)
    manager.register_team(TeamDefinition(
        "research-team", "Research team", ("openrouter-specialist",),
    ))
    engine = ContinuousPlanningEngine(
        manager, database_path=str(tmp_path / "team-planning.sqlite3"),
    )
    request = TaskRequest(
        task_id="continuous-model-task", task_type="ai.task",
        objective="Execute one explicitly model-routed planning step",
        preferred_provider="openrouter", model_name="openai/gpt-oss-20b:free",
        idempotency_key="continuous-model-task",
    )

    def builder(objective, context):
        return (TeamPlanStep(
            "research_step", "openrouter-specialist", "ai.task",
            {"task_request": request.to_dict()},
        ),)

    created = engine.create_goal(
        "goal-model-team", "Complete a model-routed research step",
        "research-team", builder,
    )
    assert created["status"] == "queued"
    service = WorkerService(
        WorkerDispatcher(queue, workers), "model-team-worker",
        idle_poll_seconds=0.01,
    )
    stats = service.run_forever(max_tasks=1)
    assert stats["jobs_completed"] == 1
    advanced = engine.advance("goal-model-team", builder)
    assert advanced["status"] == "completed"
    assert gateway.calls[0]["provider"] == "openrouter"
    assert gateway.calls[0]["model_name"] == "openai/gpt-oss-20b:free"
    service.close()
    engine.close()
