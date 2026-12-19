"""PostgreSQL-backed continuous planner process for long-running cloud goals.

The planner only schedules validated task envelopes. Model execution is performed by
separate worker processes; this default runtime pins tasks to the mock provider so
starting the planner cannot incur model charges.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
from typing import Any

from agent_team_manager import AgentTeamManager, TeamDefinition, TeamPlanStep
from ai_task_protocol import TaskRequest
from continuous_planning import ContinuousPlanningEngine, PlanningError
from planning_service import PlanningService
from postgres_task_queue import PostgreSQLTaskQueue
from worker_runtime import WorkerDefinition, WorkerRegistry


PLANNER_WORKER_ID = "cloud_model_worker"
PLANNER_TEAM_ID = "cloud_team"


def decompose_goal(objective: str) -> list[str]:
    """Create a bounded dependency-ordered baseline plan without paid inference."""
    if not isinstance(objective, str) or not objective.strip() or len(objective.strip()) > 2000:
        raise ValueError("objective must be 1-2000 characters")
    lines = []
    for line in objective.splitlines():
        item = line.strip().lstrip("-*• ").strip()
        if len(item) > 2 and item[0].isdigit() and item[1] in {".", ")"}:
            item = item[2:].strip()
        if item:
            lines.append(item)
    if 2 <= len(lines) <= 20:
        return [item[:1000] for item in lines]
    target = objective.strip()
    return [
        f"Analyze the goal, gather required context, and define acceptance criteria: {target}"[:1000],
        f"Execute the core work required to achieve the goal: {target}"[:1000],
        f"Verify deliverables, test outcomes, and record remaining blockers: {target}"[:1000],
    ]


def encode_goal(goal_id: str, objective: str, steps: list[str] | None = None) -> str:
    if not isinstance(goal_id, str) or not goal_id.strip():
        raise ValueError("goal_id is required")
    if not isinstance(objective, str) or not objective.strip() or len(objective) > 2000:
        raise ValueError("objective must be 1-2000 characters")
    if steps is None:
        steps = decompose_goal(objective)
    if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        raise ValueError("steps must contain 1-20 items")
    normalized = []
    for step in steps:
        if not isinstance(step, str) or not step.strip() or len(step.strip()) > 1000:
            raise ValueError("each step must contain 1-1000 characters")
        normalized.append(step.strip())
    encoded = json.dumps(
        {"goal_id": goal_id, "objective": objective.strip(), "steps": normalized},
        ensure_ascii=False, separators=(",", ":"), sort_keys=True,
    )
    if len(encoded) > 3900:
        raise ValueError("encoded goal exceeds the planning engine objective limit")
    return encoded


def build_goal_steps(encoded_objective: str, context: dict[str, Any]) -> tuple[TeamPlanStep, ...]:
    """Build a bounded sequential DAG; the planner never trusts model-generated routes."""
    try:
        data = json.loads(encoded_objective)
    except (TypeError, json.JSONDecodeError):
        raise ValueError("persisted cloud goal payload is invalid") from None
    if not isinstance(data, dict) or set(data) != {"goal_id", "objective", "steps"}:
        raise ValueError("persisted cloud goal payload has an invalid schema")
    goal_id = data["goal_id"]
    steps = data["steps"]
    if not isinstance(goal_id, str) or not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        raise ValueError("persisted cloud goal payload is invalid")
    if context.get("previous_steps") and context.get("replan_reason"):
        previous_steps = context["previous_steps"]
        if not isinstance(previous_steps, list) or not 1 <= len(previous_steps) <= 20:
            raise ValueError("previous plan snapshot is invalid")
        revised: list[TeamPlanStep] = []
        revision = context.get("revision", 1)
        reason = str(context.get("replan_reason", "blocked work"))[:300]
        for previous in previous_steps:
            if not isinstance(previous, dict):
                raise ValueError("previous plan step is invalid")
            step_id = previous.get("step_id")
            worker_id = previous.get("worker_id")
            task_type = previous.get("task_type")
            depends_on = previous.get("depends_on")
            payload = previous.get("payload")
            status = previous.get("status")
            if (not isinstance(step_id, str) or not isinstance(worker_id, str)
                    or not isinstance(task_type, str) or not isinstance(depends_on, list)
                    or not isinstance(payload, dict) or not isinstance(payload.get("task_request"), dict)):
                raise ValueError("previous plan step is incomplete")
            preserved_payload = json.loads(json.dumps(payload, ensure_ascii=False))
            if status in {"failed", "missing", "blocked"}:
                request = preserved_payload["task_request"]
                old_task_id = request.get("task_id")
                new_task_id = f"{goal_id}-r{revision}-{step_id}"
                if len(new_task_id) > 120:
                    raise ValueError("replanned task ID exceeds the queue limit")
                original = str(request.get("objective") or "")[:1000]
                request["task_id"] = new_task_id
                request["idempotency_key"] = new_task_id
                request["objective"] = f"Resolve the prior blocker ({reason}) and complete: {original}"[:4000]
                metadata = request.get("metadata") if isinstance(request.get("metadata"), dict) else {}
                metadata.update({"plan_revision": revision, "replanned_from_task_id": old_task_id,
                                 "replan_reason": reason})
                request["metadata"] = metadata
            revised.append(TeamPlanStep(
                step_id=step_id, worker_id=worker_id, task_type=task_type,
                payload=preserved_payload, depends_on=tuple(depends_on),
            ))
        return tuple(revised)

    result: list[TeamPlanStep] = []
    previous_step_id: str | None = None
    for index, objective in enumerate(steps, start=1):
        step_id = f"step_{index:02d}"
        task_id = f"{goal_id}-step-{index:02d}"
        request = TaskRequest(
            task_id=task_id,
            task_type="ai.task",
            objective=objective,
            preferred_provider="mock",
            idempotency_key=task_id,
            metadata={
                "source": "cloud_continuous_planner",
                "goal_id": goal_id,
                "step_id": step_id,
                "step_index": index,
            },
        )
        result.append(TeamPlanStep(
            step_id=step_id,
            worker_id=PLANNER_WORKER_ID,
            task_type="ai.task",
            payload={"task_request": request.to_dict()},
            depends_on=(previous_step_id,) if previous_step_id else (),
        ))
        previous_step_id = step_id
    return tuple(result)


def process_goal_requests(queue: Any, engine: ContinuousPlanningEngine, *,
                          builder=build_goal_steps, limit: int = 10,
                          worker_id: str | None = None) -> dict[str, int]:
    """Consume durable chat goal requests and persist idempotent multi-step plans."""
    if not callable(getattr(queue, "claim_next", None)) or not callable(getattr(queue, "complete", None)) or not callable(getattr(queue, "fail", None)):
        raise TypeError("goal intake requires a lease-based durable queue")
    if not callable(builder) or isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("builder and bounded request limit are required")
    owner = worker_id or ("cloud-planner-intake-" + socket.gethostname())
    claimed = created = failed = 0
    for _ in range(limit):
        job = queue.claim_next(owner, lease_seconds=90, task_types=("planner.goal.request",))
        if job is None:
            break
        claimed += 1
        token = job.get("lease_token")
        try:
            payload = job.get("payload")
            if not isinstance(payload, dict):
                raise ValueError("goal request payload is invalid")
            goal_id = payload.get("goal_id")
            objective = payload.get("objective")
            if (not isinstance(goal_id, str) or not goal_id.strip()
                    or not isinstance(objective, str) or not objective.strip()
                    or len(objective) > 2000):
                raise ValueError("goal request fields are invalid")
            existing = next((item for item in engine.list_goals(include_completed=True, limit=100)
                             if item.get("goal_id") == goal_id), None)
            if existing is not None:
                if existing.get("objective") != objective.strip():
                    raise ValueError("goal ID already belongs to a different objective")
                result = engine.get_goal(goal_id)
            else:
                encoded = encode_goal(goal_id, objective, decompose_goal(objective))
                result = engine.create_goal(goal_id, encoded, PLANNER_TEAM_ID, builder)
            queue.complete(job["id"], owner, {
                "goal_id": goal_id, "status": result.get("status", "accepted"),
                "plan_revision": result.get("revision"), "step_count": len(result.get("steps", [])),
            }, lease_token=token)
            created += 1
        except Exception as exc:
            failed += 1
            try:
                queue.fail(
                    job["id"], owner, f"goal request failed: {type(exc).__name__}",
                    retry_delay_seconds=5, retryable=not isinstance(exc, (ValueError, TypeError)),
                    lease_token=token,
                )
            except Exception:
                pass
    return {"claimed": claimed, "created": created, "failed": failed}


def build_runtime(database_url: str | None = None):
    url = (database_url or os.getenv("GEOLINK_DATABASE_URL", "")).strip()
    if not url:
        raise ValueError("GEOLINK_DATABASE_URL is required for the cloud planner")
    queue = PostgreSQLTaskQueue(url)
    workers = WorkerRegistry()
    # The planner needs the trusted route definition, not a second execution handler.
    workers.register(
        WorkerDefinition(
            PLANNER_WORKER_ID, "GeoLink cloud model worker", "general",
            ("ai.task",), capabilities=("durable-background-task",), model_provider="mock",
        ),
        lambda payload, context: {"scheduled": True},
    )
    manager = AgentTeamManager(workers, queue)
    manager.register_team(TeamDefinition(
        PLANNER_TEAM_ID, "GeoLink cloud task team", (PLANNER_WORKER_ID,),
        "Validated sequential task plans dispatched to the shared PostgreSQL queue.",
    ))
    owner = "planner-" + socket.gethostname()
    engine = ContinuousPlanningEngine(
        manager, database_url=url, planner_owner_id=owner,
        planner_lease_name="geolink-cloud-continuous-planner",
        planner_lease_seconds=30,
    )
    return queue, engine


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GeoLink PostgreSQL continuous planner")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-goal", help="Persist and dispatch a multi-step background goal")
    create.add_argument("--goal-id", required=True)
    create.add_argument("--objective", required=True)
    create.add_argument("--step", action="append", dest="steps",
                        help="Repeat once per ordered execution step (1-20).")
    status = sub.add_parser("status", help="List persisted cloud planning goals")
    status.add_argument("--include-completed", action="store_true")
    run = sub.add_parser("run", help="Run the continuous planner loop")
    run.add_argument("--max-cycles", type=int, default=None)
    args = parser.parse_args(argv)

    queue, engine = build_runtime()
    try:
        if args.command == "create-goal":
            steps = args.steps or decompose_goal(args.objective)
            encoded = encode_goal(args.goal_id, args.objective, steps)
            result = engine.create_goal(args.goal_id, encoded, PLANNER_TEAM_ID, build_goal_steps)
            _print_json(result)
            return 0
        if args.command == "status":
            _print_json(engine.list_goals(include_completed=args.include_completed))
            return 0

        interval = float(os.getenv("GEOLINK_PLANNER_INTERVAL_SECONDS", "5"))
        service = PlanningService(
            engine, build_goal_steps, interval_seconds=interval,
            before_cycle=lambda: process_goal_requests(queue, engine, builder=build_goal_steps),
        )
        def stop_service(_signum: int, _frame: Any) -> None:
            service.request_stop()
        signal.signal(signal.SIGTERM, stop_service)
        signal.signal(signal.SIGINT, stop_service)
        try:
            _print_json(service.run_forever(max_cycles=args.max_cycles))
        finally:
            service.close()
        return 0
    finally:
        queue.close()


if __name__ == "__main__":
    raise SystemExit(main())
