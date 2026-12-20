"""Strict adapter for model-proposed plans.

The injected generator must itself be a trusted, governed application callback. Model
output is untrusted proposal data: AgentTeamManager still validates every route and
ContinuousPlanningEngine rejects credential-like payload fields before persistence.
"""
from __future__ import annotations

import json
from typing import Any, Callable

from agent_team_manager import TeamPlanStep
from continuous_planning import PlanningError


PlanGenerator = Callable[[str, dict[str, Any]], str | dict[str, Any]]


class ModelPlanBuilder:
    def __init__(self, generate_plan: PlanGenerator, *, max_steps: int = 200) -> None:
        if not callable(generate_plan):
            raise TypeError("generate_plan must be a trusted callable")
        if (not isinstance(max_steps, int) or isinstance(max_steps, bool)
                or not 1 <= max_steps <= 200):
            raise ValueError("max_steps must be an integer between 1 and 200")
        self.generate_plan = generate_plan
        self.max_steps = max_steps

    def __call__(self, objective: str, context: dict[str, Any]) -> tuple[TeamPlanStep, ...]:
        try:
            response = self.generate_plan(objective, dict(context))
        except Exception:
            raise PlanningError("model planning request failed") from None
        if isinstance(response, dict):
            if response.get("status") != "completed" or not isinstance(response.get("summary"), str):
                raise PlanningError("model planning response is not a completed task result")
            raw = response["summary"]
        elif isinstance(response, str):
            raw = response
        else:
            raise PlanningError("model planning response must be JSON text or a completed task result")
        if len(raw.encode("utf-8")) > 256 * 1024:
            raise PlanningError("model planning response exceeds the 256 KiB limit")
        try:
            decoded = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            raise PlanningError("model planning response must be valid JSON") from None
        if isinstance(decoded, dict) and set(decoded) == {"steps"}:
            decoded = decoded["steps"]
        if not isinstance(decoded, list) or not 1 <= len(decoded) <= self.max_steps:
            raise PlanningError("model plan must contain between 1 and max_steps steps")

        steps = []
        required = {"step_id", "worker_id", "task_type", "payload", "depends_on"}
        for item in decoded:
            if not isinstance(item, dict) or set(item) != required:
                raise PlanningError("each model plan step must contain exactly the required fields")
            if not isinstance(item["payload"], dict):
                raise PlanningError("model plan step payload must be an object")
            if not isinstance(item["depends_on"], list):
                raise PlanningError("model plan dependencies must be a list")
            if any(not isinstance(dep, str) for dep in item["depends_on"]):
                raise PlanningError("model plan dependencies must contain strings")
            if any(not isinstance(item[key], str) for key in ("step_id", "worker_id", "task_type")):
                raise PlanningError("model plan identifiers and routes must be strings")
            steps.append(TeamPlanStep(
                step_id=item["step_id"], worker_id=item["worker_id"],
                task_type=item["task_type"], payload=item["payload"],
                depends_on=tuple(item["depends_on"]),
            ))
        return tuple(steps)
