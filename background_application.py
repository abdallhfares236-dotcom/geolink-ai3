"""Composition root for GeoLink's supervised, long-running background application.

The caller supplies an already policy-configured WorkerService and a trusted planning
generator. This module wires durable queue execution, team validation, persistent
planning, and process supervision; it does not create provider credentials or grant
new worker permissions.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from agent_team_manager import AgentTeamManager, TeamDefinition
from background_runtime import BackgroundRuntime
from continuous_planning import ContinuousPlanningEngine
from model_plan_builder import ModelPlanBuilder
from planning_service import PlanningService
from worker_runtime import WorkerRegistry


@dataclass
class BackgroundApplication:
    """Public application facade around the long-running GeoLink runtime."""

    runtime: BackgroundRuntime
    planning: ContinuousPlanningEngine
    planning_service: PlanningService
    worker_service: Any
    team_manager: AgentTeamManager
    team_id: str

    def submit_goal(self, goal_id: str, objective: str) -> dict[str, Any]:
        """Persist a goal and enqueue only its validated, dependency-ready steps."""
        return self.planning.create_goal(
            goal_id, objective, self.team_id, self.planning_service.builder
        )

    def get_goal(self, goal_id: str) -> dict[str, Any]:
        return self.planning.get_goal(goal_id)

    def list_goals(self, *, include_completed: bool = False, limit: int = 100) -> list[dict[str, Any]]:
        return self.planning.list_goals(
            include_completed=include_completed, limit=limit
        )

    def health_snapshot(self) -> dict[str, Any]:
        return self.runtime.health_snapshot()

    def request_stop(self) -> None:
        self.runtime.request_stop()

    def run_forever(self) -> dict[str, Any]:
        return self.runtime.run_forever()


def build_background_application(
    worker_service: Any,
    *,
    team: TeamDefinition,
    plan_generator: Callable[[str, dict[str, Any]], str | dict[str, Any]],
    planning_database_path: str = "data/continuous_plans.sqlite3",
    planning_interval_seconds: float = 10.0,
    max_goals_per_cycle: int = 20,
    max_plan_steps: int = 200,
    shutdown_timeout_seconds: float = 30.0,
) -> BackgroundApplication:
    """Wire an already configured worker service into the supervised app.

    Worker handlers must be trusted application callables registered before this
    function is called. The plan generator must be a trusted adapter to an approved
    model or deterministic planner; its output is treated as untrusted proposal data
    and validated by ModelPlanBuilder, AgentTeamManager, and the planning engine.
    """
    dispatcher = getattr(worker_service, "dispatcher", None)
    registry = getattr(dispatcher, "registry", None)
    queue = getattr(dispatcher, "queue", None)
    if not isinstance(registry, WorkerRegistry):
        raise TypeError("worker_service must expose a WorkerDispatcher with WorkerRegistry")
    if queue is None:
        raise TypeError("worker_service dispatcher must expose its durable queue")
    if not callable(getattr(worker_service, "run_forever", None)) or not callable(
        getattr(worker_service, "request_stop", None)
    ):
        raise TypeError("worker_service must expose run_forever and request_stop")
    if not isinstance(team, TeamDefinition):
        raise TypeError("team must be a TeamDefinition")
    if not callable(plan_generator):
        raise TypeError("plan_generator must be a trusted callable")

    manager = AgentTeamManager(registry, queue)
    manager.register_team(team)
    builder = ModelPlanBuilder(plan_generator, max_steps=max_plan_steps)
    planning = ContinuousPlanningEngine(manager, database_path=planning_database_path)
    planning_service = PlanningService(
        planning,
        builder,
        interval_seconds=planning_interval_seconds,
        max_goals_per_cycle=max_goals_per_cycle,
    )
    runtime = BackgroundRuntime(
        worker_service,
        planning_service,
        join_timeout_seconds=shutdown_timeout_seconds,
    )
    return BackgroundApplication(
        runtime=runtime,
        planning=planning,
        planning_service=planning_service,
        worker_service=worker_service,
        team_manager=manager,
        team_id=team.team_id,
    )
