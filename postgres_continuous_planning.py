"""PostgreSQL-backed continuous planner with fenced metadata writes.

The existing ContinuousPlanningEngine remains the local SQLite implementation.
This adapter keeps plan revisions, step/job mappings, inherited completions and
events in the shared institutional PostgreSQL store. Queue enqueue remains an
idempotent external transaction; deterministic queue idempotency keys make a
retry safe if the process stops before recording the returned job mapping.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from typing import Any, Callable, Iterable
from uuid import uuid4

from agent_team_manager import AgentTeamManager, TeamPlan, TeamPlanStep
from continuous_planning import ContinuousPlanningEngine, PlanBuilder, PlanningError
from planning_store import PlanningStore, require_planning_store
from postgres_institutional_state import InstitutionalStateConflict


class PostgreSQLContinuousPlanningEngine:
    """Shared multi-host planner using PostgreSQL revisions and scheduler fencing.

    A short scheduler lease protects every mutable planning-metadata operation.
    Model/planning callbacks run outside the lease; the active revision is checked
    again before publishing so a concurrent plan cannot be overwritten.
    """

    def __init__(
        self,
        manager: AgentTeamManager,
        state_store: PlanningStore,
        *,
        scheduler_name: str = "continuous-planner",
        owner_id: str | None = None,
        lease_seconds: float = 30.0,
    ) -> None:
        if not isinstance(manager, AgentTeamManager):
            raise TypeError("manager must be an AgentTeamManager")
        state_store = require_planning_store(state_store)
        if not isinstance(scheduler_name, str) or not scheduler_name.strip():
            raise ValueError("scheduler_name is required")
        if owner_id is None:
            owner_id = "planner-" + uuid4().hex
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 120:
            raise ValueError("owner_id must be a non-empty identifier of at most 120 characters")
        if (
            isinstance(lease_seconds, bool)
            or not isinstance(lease_seconds, (int, float))
            or not 1 <= float(lease_seconds) <= 300
        ):
            raise ValueError("lease_seconds must be between 1 and 300")
        self.manager = manager
        self.queue = manager.queue
        self.state_store = state_store
        self.scheduler_name = scheduler_name.strip()
        self.owner_id = owner_id.strip()
        self.lease_seconds = float(lease_seconds)

    @contextmanager
    def _lease(self):
        lease = self.state_store.acquire_scheduler_lease(
            scheduler_name=self.scheduler_name,
            owner_id=self.owner_id,
            lease_seconds=self.lease_seconds,
        )
        if lease is None:
            raise InstitutionalStateConflict("another planner currently owns the scheduler lease")
        try:
            yield lease
        finally:
            # Expiry is the recovery path if release cannot reach PostgreSQL.
            try:
                self.state_store.release_scheduler_lease(
                    scheduler_name=self.scheduler_name,
                    owner_id=self.owner_id,
                    fencing_generation=lease["fencing_generation"],
                )
            except Exception:
                pass

    @staticmethod
    def _goal_id(value: str) -> str:
        return ContinuousPlanningEngine._goal_id(value)

    @staticmethod
    def _plan_json(plan: TeamPlan) -> dict[str, Any]:
        return json.loads(ContinuousPlanningEngine._serialize(plan))

    def _active(self, goal_id: str) -> tuple[dict[str, Any], TeamPlan, int]:
        goal = self.state_store.get_goal(goal_id)
        raw = goal["plan_json"]
        if isinstance(raw, str):
            raw = json.loads(raw)
        if not isinstance(raw, dict):
            raise PlanningError("persisted plan is corrupt")
        plan = ContinuousPlanningEngine._deserialize(
            json.dumps(raw, ensure_ascii=False, allow_nan=False)
        )
        return goal, plan, int(goal["active_revision"])

    def _snapshot(self, goal_id: str, plan: TeamPlan, revision: int) -> dict[str, Any]:
        inherited = set(self.state_store.get_completed_steps(goal_id, revision))
        mappings = self.state_store.get_plan_jobs(goal_id, revision)
        states: dict[str, dict[str, Any]] = {}
        completed = set(inherited)
        for row in mappings:
            job = self.queue.get(row["job_id"])
            status = job.get("status") if job else "missing"
            states[row["step_id"]] = {"status": status, "job_id": row["job_id"]}
            if status == "completed":
                completed.add(row["step_id"])

        for step in plan.steps:
            if step.step_id in completed:
                states[step.step_id] = {"status": "completed"}
            elif step.step_id not in states:
                dependencies = set(step.depends_on)
                failed = [
                    dependency for dependency in dependencies
                    if states.get(dependency, {}).get("status")
                    in {"failed", "missing", "blocked"}
                ]
                if failed:
                    states[step.step_id] = {"status": "blocked", "blocked_by": failed}
                elif dependencies.issubset(completed):
                    states[step.step_id] = {"status": "pending"}
                else:
                    states[step.step_id] = {"status": "waiting"}

        statuses = [states[step.step_id]["status"] for step in plan.steps]
        if all(status == "completed" for status in statuses):
            run_status = "completed"
        elif any(status in {"failed", "missing", "blocked"} for status in statuses):
            run_status = "blocked"
        elif any(status == "running" for status in statuses):
            run_status = "running"
        elif any(status == "queued" for status in statuses):
            run_status = "queued"
        else:
            run_status = "pending"
        return {
            "goal_id": goal_id,
            "revision": revision,
            "run_id": plan.run_id,
            "status": run_status,
            "steps": [
                {"step_id": step.step_id, **states[step.step_id]}
                for step in plan.steps
            ],
        }

    def _dispatch_ready_locked(
        self,
        goal_id: str,
        lease: dict[str, Any],
        *,
        max_parallel_steps: int = 4,
    ) -> dict[str, Any]:
        if (
            isinstance(max_parallel_steps, bool)
            or not isinstance(max_parallel_steps, int)
            or not 1 <= max_parallel_steps <= 64
        ):
            raise ValueError("max_parallel_steps must be an integer between 1 and 64")
        _, plan, revision = self._active(goal_id)
        snapshot = self._snapshot(goal_id, plan, revision)
        completed = {
            step["step_id"] for step in snapshot["steps"]
            if step["status"] == "completed"
        }
        already_scheduled = {
            step["step_id"] for step in snapshot["steps"] if step.get("job_id")
        }
        active_count = sum(
            step["status"] in {"queued", "running"} for step in snapshot["steps"]
        )
        available_slots = max(0, max_parallel_steps - active_count)
        scheduled = self.manager.enqueue_ready_steps(
            plan,
            completed_step_ids=completed,
            already_scheduled_step_ids=already_scheduled,
            max_new_steps=available_slots,
        ) if available_slots else []

        mappings = [
            {"step_id": item["step_id"], "job_id": item["job"]["id"]}
            for item in scheduled
        ]
        statuses = {step["step_id"]: step["status"] for step in snapshot["steps"]}
        for item in scheduled:
            statuses[item["step_id"]] = item["job"].get("status", "queued")
        values = [statuses.get(step.step_id, "pending") for step in plan.steps]
        if values and all(value == "completed" for value in values):
            dispatch_status = "completed"
        elif any(value in {"failed", "missing", "blocked"} for value in values):
            dispatch_status = "blocked"
        elif any(value == "running" for value in values):
            dispatch_status = "running"
        elif any(value == "queued" for value in values):
            dispatch_status = "queued"
        else:
            dispatch_status = "pending"
        details = {
            "status": dispatch_status,
            "enqueued_count": len(scheduled),
            "step_ids": sorted(item["step_id"] for item in scheduled),
        }
        event_material = json.dumps(
            {
                "goal_id": goal_id,
                "revision": revision,
                "status": dispatch_status,
                "jobs": sorted(mappings, key=lambda item: item["step_id"]),
                "details": details,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        event_id = "dispatch-" + hashlib.sha256(event_material.encode("utf-8")).hexdigest()[:48]
        self.state_store.record_plan_dispatch(
            goal_id=goal_id,
            revision=revision,
            jobs=mappings,
            status=dispatch_status,
            event_id=event_id,
            details=details,
            scheduler_name=self.scheduler_name,
            scheduler_owner_id=self.owner_id,
            fencing_generation=lease["fencing_generation"],
        )
        return self._snapshot(goal_id, plan, revision)

    def create_goal(
        self,
        goal_id: str,
        objective: str,
        team_id: str,
        builder: PlanBuilder,
    ) -> dict[str, Any]:
        goal_id = self._goal_id(goal_id)
        if not isinstance(objective, str) or not objective.strip() or len(objective) > 4000:
            raise ValueError("objective must be 1-4000 characters")
        if not callable(builder):
            raise TypeError("builder must be a trusted callable")
        try:
            proposed = tuple(builder(objective.strip(), {"revision": 1, "previous_status": {}}))
            plan = self.manager.create_plan(team_id, f"{goal_id}-r1", proposed)
            plan_json = self._plan_json(plan)
        except PlanningError:
            raise
        except Exception as exc:
            raise PlanningError(f"initial plan rejected: {type(exc).__name__}") from None

        self.state_store.create_goal(
            goal_id=goal_id,
            objective=objective.strip(),
            team_id=team_id,
            run_id=plan.run_id,
            plan=plan_json,
            event_id=goal_id + "-created",
        )
        with self._lease() as lease:
            return self._dispatch_ready_locked(goal_id, lease)

    def get_goal(self, goal_id: str) -> dict[str, Any]:
        goal_id = self._goal_id(goal_id)
        _, plan, revision = self._active(goal_id)
        return self._snapshot(goal_id, plan, revision)

    def dispatch_ready(
        self, goal_id: str, *, max_parallel_steps: int = 4,
    ) -> dict[str, Any]:
        goal_id = self._goal_id(goal_id)
        with self._lease() as lease:
            return self._dispatch_ready_locked(
                goal_id, lease, max_parallel_steps=max_parallel_steps
            )

    def replan(self, goal_id: str, builder: PlanBuilder, *, reason: str) -> dict[str, Any]:
        goal_id = self._goal_id(goal_id)
        if not callable(builder) or not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise ValueError("a trusted builder and concise replan reason are required")

        previous_goal, previous_plan, previous_revision = self._active(goal_id)
        previous_state = self._snapshot(goal_id, previous_plan, previous_revision)
        completed_before_build = {
            step["step_id"] for step in previous_state["steps"]
            if step["status"] == "completed"
        }
        new_revision = previous_revision + 1
        run_id = f"{goal_id}-r{new_revision}"
        context = {
            "revision": new_revision,
            "previous_revision": previous_revision,
            "previous_status": {
                step["step_id"]: step["status"] for step in previous_state["steps"]
            },
            "verified_completed_step_ids": sorted(completed_before_build),
            "replan_reason": reason.strip(),
        }
        try:
            proposed = tuple(builder(previous_goal["objective"], context))
            plan = self.manager.create_plan(previous_goal["team_id"], run_id, proposed)
            new_by_id = {step.step_id: step for step in plan.steps}
            old_by_id = {step.step_id: step for step in previous_plan.steps}
            if not completed_before_build.issubset(new_by_id):
                raise PlanningError("replan must retain every verified completed step id")
            for step_id in completed_before_build:
                old_step, new_step = old_by_id[step_id], new_by_id[step_id]
                if (
                    old_step.worker_id, old_step.task_type, old_step.payload, old_step.depends_on
                ) != (
                    new_step.worker_id, new_step.task_type, new_step.payload, new_step.depends_on
                ):
                    raise PlanningError("replan cannot rewrite a verified completed step")
            plan_json = self._plan_json(plan)
        except PlanningError:
            raise
        except Exception as exc:
            raise PlanningError(f"replan rejected: {type(exc).__name__}") from None

        with self._lease() as lease:
            current_goal, current_plan, current_revision = self._active(goal_id)
            if current_revision != previous_revision:
                raise InstitutionalStateConflict("goal changed while the replacement plan was being built")
            current_state = self._snapshot(goal_id, current_plan, current_revision)
            completed_now = {
                step["step_id"] for step in current_state["steps"]
                if step["status"] == "completed"
            }
            if not completed_now.issubset(new_by_id):
                raise PlanningError("replan must retain every newly verified completed step id")
            for step_id in completed_now:
                old_step, new_step = (
                    {step.step_id: step for step in current_plan.steps}[step_id],
                    new_by_id[step_id],
                )
                if (
                    old_step.worker_id, old_step.task_type, old_step.payload, old_step.depends_on
                ) != (
                    new_step.worker_id, new_step.task_type, new_step.payload, new_step.depends_on
                ):
                    raise PlanningError("replan cannot rewrite a newly verified completed step")

            self.state_store.publish_revision(
                goal_id=goal_id,
                expected_revision=previous_revision,
                run_id=run_id,
                plan=plan_json,
                status="pending",
                event_id=goal_id + "-replan-" + uuid4().hex,
                scheduler_name=self.scheduler_name,
                scheduler_owner_id=self.owner_id,
                fencing_generation=lease["fencing_generation"],
                details={
                    "from_revision": previous_revision,
                    "reason": reason.strip(),
                    "preserved_completed_count": len(completed_now),
                },
                completed_steps=sorted(completed_now),
            )
            return self._dispatch_ready_locked(goal_id, lease)

    def advance(self, goal_id: str, builder: PlanBuilder) -> dict[str, Any]:
        current = self.get_goal(goal_id)
        if any(step["status"] in {"failed", "missing"} for step in current["steps"]):
            return self.replan(
                goal_id,
                builder,
                reason="automatic recovery after failed or missing queue job",
            )
        return self.dispatch_ready(goal_id)

    def list_goals(
        self, *, include_completed: bool = False, limit: int = 100,
    ) -> list[dict[str, Any]]:
        return self.state_store.list_goals(
            include_completed=include_completed, limit=limit
        )

    def advance_all(self, builder: PlanBuilder, *, max_goals: int = 20) -> dict[str, Any]:
        if not callable(builder):
            raise TypeError("builder must be a trusted callable")
        if (
            isinstance(max_goals, bool)
            or not isinstance(max_goals, int)
            or not 1 <= max_goals <= 100
        ):
            raise ValueError("max_goals must be an integer between 1 and 100")
        goals = self.list_goals(limit=max_goals)
        outcomes = []
        for goal in goals:
            try:
                state = self.advance(goal["goal_id"], builder)
                outcomes.append({"goal_id": goal["goal_id"], "status": state["status"]})
            except Exception as exc:
                outcomes.append({
                    "goal_id": goal["goal_id"],
                    "status": "error",
                    "error_type": type(exc).__name__,
                })
        return {
            "processed": len(outcomes),
            "completed": sum(item["status"] == "completed" for item in outcomes),
            "blocked": sum(item["status"] == "blocked" for item in outcomes),
            "errors": sum(item["status"] == "error" for item in outcomes),
            "goals": outcomes,
        }

    def list_events(self, goal_id: str, limit: int = 100) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        safe_limit = max(1, min(limit, 500))
        return [
            {
                "event_id": event["event_id"],
                "revision": event["revision"],
                "event_type": event["event_type"],
                "detail": event["detail_json"],
                "created_at": event["created_at"],
            }
            for event in self.state_store.list_events(
                self._goal_id(goal_id), limit=safe_limit
            )
        ]
