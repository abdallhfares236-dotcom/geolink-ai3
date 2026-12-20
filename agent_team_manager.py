"""Registry and dependency-aware planning for GeoLink agent teams.

Teams coordinate explicitly registered trusted workers. This module does not create
model-powered agents, execute generated code, or bypass worker/tool permissions.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Iterable, Protocol

from worker_runtime import WorkerRegistry


class TeamTaskQueue(Protocol):
    """Minimal queue contract shared by local and PostgreSQL workers."""

    def enqueue(
        self,
        task_type: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str,
        max_attempts: int = 3,
    ) -> dict[str, Any]: ...


_TEAM_ID = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_STEP_ID = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")


@dataclass(frozen=True)
class TeamDefinition:
    team_id: str
    name: str
    worker_ids: tuple[str, ...]
    description: str = ""


@dataclass(frozen=True)
class TeamPlanStep:
    step_id: str
    worker_id: str
    task_type: str
    payload: dict[str, Any]
    depends_on: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class TeamPlan:
    team_id: str
    run_id: str
    steps: tuple[TeamPlanStep, ...]


class AgentTeamManager:
    """Validates teams and releases only dependency-ready steps to the durable queue."""

    def __init__(self, workers: WorkerRegistry, queue: TeamTaskQueue) -> None:
        if not isinstance(workers, WorkerRegistry):
            raise TypeError("workers must be a WorkerRegistry")
        if not callable(getattr(queue, "enqueue", None)):
            raise TypeError("queue must provide the durable enqueue contract")
        self.workers = workers
        self.queue = queue
        self._teams: dict[str, TeamDefinition] = {}

    def register_team(self, definition: TeamDefinition) -> None:
        if not isinstance(definition, TeamDefinition):
            raise TypeError("definition must be a TeamDefinition")
        if not isinstance(definition.team_id, str) or not _TEAM_ID.fullmatch(definition.team_id):
            raise ValueError("invalid team_id")
        if not isinstance(definition.name, str) or not definition.name.strip() or len(definition.name) > 100:
            raise ValueError("team name must be a non-empty string of at most 100 characters")
        if not isinstance(definition.description, str) or len(definition.description) > 500:
            raise ValueError("description must be a string of at most 500 characters")
        if not isinstance(definition.worker_ids, (tuple, list)) or not definition.worker_ids:
            raise ValueError("a team must contain at least one registered worker")
        if any(not isinstance(worker_id, str) or not worker_id.strip()
               for worker_id in definition.worker_ids):
            raise ValueError("worker ids must be non-empty strings")
        if len(set(definition.worker_ids)) != len(definition.worker_ids):
            raise ValueError("duplicate worker ids in team")
        if definition.team_id in self._teams:
            raise ValueError("team already registered")
        for worker_id in definition.worker_ids:
            if self.workers.get(worker_id) is None:
                raise ValueError(f"worker is not registered: {worker_id}")
        self._teams[definition.team_id] = TeamDefinition(
            definition.team_id, definition.name, tuple(definition.worker_ids), definition.description
        )

    def get_team(self, team_id: str) -> TeamDefinition | None:
        return self._teams.get(team_id)

    def list_teams(self) -> list[dict[str, Any]]:
        return [
            {"team_id": team.team_id, "name": team.name,
             "worker_ids": list(team.worker_ids), "description": team.description}
            for team in self._teams.values()
        ]

    def create_plan(
        self, team_id: str, run_id: str, steps: Iterable[TeamPlanStep]
    ) -> TeamPlan:
        if not isinstance(team_id, str):
            raise ValueError("team_id must be a string")
        team = self._teams.get(team_id)
        if team is None:
            raise ValueError("team is not registered")
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise ValueError("invalid run_id")
        plan_steps = tuple(steps)
        if not plan_steps:
            raise ValueError("a team plan must contain at least one step")

        known: set[str] = set()
        for step in plan_steps:
            if not isinstance(step, TeamPlanStep):
                raise TypeError("all plan entries must be TeamPlanStep instances")
            if not isinstance(step.step_id, str) or not _STEP_ID.fullmatch(step.step_id):
                raise ValueError("invalid step_id")
            if step.step_id in known:
                raise ValueError("duplicate step_id")
            if not isinstance(step.payload, dict):
                raise ValueError("step payload must be a JSON object")
            if not isinstance(step.depends_on, (tuple, list)):
                raise ValueError("depends_on must be a tuple or list")
            if any(not isinstance(dep, str) or not _STEP_ID.fullmatch(dep)
                   for dep in step.depends_on):
                raise ValueError("dependencies must be valid step id strings")
            if len(set(step.depends_on)) != len(step.depends_on):
                raise ValueError("duplicate dependencies")
            if step.step_id in step.depends_on:
                raise ValueError("a step cannot depend on itself")
            if any(dep not in known for dep in step.depends_on):
                raise ValueError("dependencies must refer to earlier steps in this plan")
            if not isinstance(step.worker_id, str) or not step.worker_id:
                raise ValueError("worker_id is required")
            if step.worker_id not in team.worker_ids:
                raise ValueError("step worker is not a member of this team")
            if not isinstance(step.task_type, str) or not step.task_type.strip():
                raise ValueError("task_type is required")
            registered = self.workers.get(step.worker_id)
            if registered is None or step.task_type not in registered.definition.task_types:
                raise ValueError("worker is not registered for the requested task type")
            known.add(step.step_id)

        return TeamPlan(team_id=team_id, run_id=run_id, steps=plan_steps)

    def enqueue_ready_steps(
        self,
        plan: TeamPlan,
        *,
        completed_step_ids: Iterable[str] = (),
        already_scheduled_step_ids: Iterable[str] = (),
        max_new_steps: int | None = None,
        max_attempts: int = 3,
    ) -> list[dict[str, Any]]:
        if not isinstance(plan, TeamPlan) or not isinstance(plan.team_id, str):
            raise ValueError("plan must belong to a registered team")
        # Revalidate plans at the queue boundary; callers may construct TeamPlan directly.
        plan = self.create_plan(plan.team_id, plan.run_id, plan.steps)
        if isinstance(completed_step_ids, (str, bytes)):
            raise ValueError("completed_step_ids must be an iterable of step ids")
        completed_items = tuple(completed_step_ids)
        if any(not isinstance(item, str) for item in completed_items):
            raise ValueError("completed_step_ids must contain only strings")
        completed = set(completed_items)
        if isinstance(already_scheduled_step_ids, (str, bytes)):
            raise ValueError("already_scheduled_step_ids must be an iterable of step ids")
        scheduled_items = tuple(already_scheduled_step_ids)
        if any(not isinstance(item, str) for item in scheduled_items):
            raise ValueError("already_scheduled_step_ids must contain only strings")
        already_scheduled = set(scheduled_items)
        if isinstance(max_new_steps, bool) or (
            max_new_steps is not None and (not isinstance(max_new_steps, int) or max_new_steps < 1)
        ):
            raise ValueError("max_new_steps must be a positive integer or None")
        plan_by_id = {step.step_id: step for step in plan.steps}
        plan_ids = set(plan_by_id)
        if not completed.issubset(plan_ids):
            raise ValueError("completed_step_ids contains steps outside this plan")
        if not already_scheduled.issubset(plan_ids):
            raise ValueError("already_scheduled_step_ids contains steps outside this plan")
        if any(not set(plan_by_id[step_id].depends_on).issubset(completed)
               for step_id in completed):
            raise ValueError("completed steps must include all of their dependencies")

        enqueued: list[dict[str, Any]] = []
        for step in plan.steps:
            if step.step_id in completed or step.step_id in already_scheduled:
                continue
            if not set(step.depends_on).issubset(completed):
                continue
            if max_new_steps is not None and len(enqueued) >= max_new_steps:
                break
            payload = dict(step.payload)
            payload["_geolink"] = {
                "team_id": plan.team_id,
                "run_id": plan.run_id,
                "step_id": step.step_id,
                "depends_on": list(step.depends_on),
            }
            result = self.queue.enqueue(
                step.task_type,
                payload,
                idempotency_key=f"team:{plan.team_id}:{plan.run_id}:{step.step_id}",
                max_attempts=max_attempts,
            )
            enqueued.append({
                "step_id": step.step_id,
                "created": result["created"],
                "job": result["job"],
            })
        return enqueued
