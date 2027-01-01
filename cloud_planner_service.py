"""PostgreSQL-backed continuous planner process for long-running cloud goals.

The planner schedules validated task envelopes. Worker processes apply their own
provider policy (mock by default). Optional plan generation uses only an explicitly
allowed OpenRouter free model; paid planning inference is never enabled here.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
import re
import signal
import socket
import threading
from typing import Any, Mapping

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from agent_team_manager import AgentTeamManager, TeamDefinition, TeamPlanStep
from ai_task_protocol import TaskRequest
from continuous_planning import ContinuousPlanningEngine, PlanningError
from agent_protocol import AgentMessage

# The deterministic planner has no gateway dependency. A free-model gateway can be
# injected when the provider-neutral agent gateway package is installed.
OPENROUTER_FREE_PREFIX = "openrouter/"
GOAL_REQUEST_LEASE_SECONDS = 90
GOAL_REQUEST_HEARTBEAT_INTERVAL_SECONDS = 30.0
try:
    from agent_gateway_factory import create_agent_gateway
except ImportError:  # pragma: no cover - exercised by deterministic deployments
    create_agent_gateway = None
from planning_service import PlanningService
from postgres_task_queue import PostgreSQLTaskQueue
from worker_runtime import WorkerDefinition, WorkerRegistry
from agent_capability_framework import SkillRegistry, route_specialist


PLANNER_WORKER_ID = "cloud_model_worker"
PLANNER_TEAM_ID = "cloud_team"


def normalize_postgres_database_url(database_url: str) -> str:
    """Normalize provider-style PostgreSQL schemes to the installed psycopg 3 dialect."""
    if not isinstance(database_url, str) or not database_url.strip():
        raise ValueError("a PostgreSQL database URL is required")
    try:
        parsed = make_url(database_url.strip())
    except Exception as exc:
        raise ValueError("GEOLINK_DATABASE_URL is not a valid SQLAlchemy URL") from exc
    if parsed.drivername not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise ValueError("GEOLINK_DATABASE_URL must use a PostgreSQL scheme")
    return parsed.set(drivername="postgresql+psycopg").render_as_string(hide_password=False)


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


def _normalize_model_plan(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or set(payload) != {"steps"}:
        raise ValueError("planner output schema is invalid")
    raw_steps = payload["steps"]
    if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= 20:
        raise ValueError("planner must return 1-20 steps")
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_steps:
        if not isinstance(item, dict) or set(item) != {"id", "objective", "depends_on"}:
            raise ValueError("planner step schema is invalid")
        step_id = item["id"]
        objective = item["objective"]
        dependencies = item["depends_on"]
        if (not isinstance(step_id, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", step_id)
                or step_id in seen):
            raise ValueError("planner step ID is invalid or duplicated")
        if not isinstance(objective, str) or not objective.strip() or len(objective.strip()) > 1000:
            raise ValueError("planner step objective is invalid")
        if (not isinstance(dependencies, list) or len(dependencies) > 20
                or any(not isinstance(dep, str) or dep not in seen for dep in dependencies)
                or len(set(dependencies)) != len(dependencies)):
            raise ValueError("planner dependencies must reference earlier steps only")
        normalized.append({
            "id": step_id, "objective": objective.strip(),
            "depends_on": list(dependencies),
        })
        seen.add(step_id)
    return normalized


def select_goal_plan(
    objective: str,
    *,
    environ: Mapping[str, str] | None = None,
    gateway_factory: Any | None = None,
) -> tuple[list[str] | list[dict[str, Any]], str]:
    """Use only an explicitly configured free model; otherwise use deterministic planning."""
    env = os.environ if environ is None else environ
    fallback = decompose_goal(objective)
    selection = str(env.get("GEOLINK_PLANNER_MODEL", "")).strip()
    if not selection.startswith(OPENROUTER_FREE_PREFIX) or not selection.endswith(":free"):
        return fallback, "deterministic"
    prompt = (
        "Create a dependency-aware work plan for the goal below. Return JSON only, "
        'with exactly this schema: {"steps":[{"id":"analyze",'
        '"objective":"...","depends_on":[]}]}. '
        "Use 2-8 concise steps, IDs matching [a-z][a-z0-9_-]{0,39}, and list only "
        "dependencies on earlier step IDs. Do not assign workers, choose providers, "
        "request secrets, or propose external side effects.\nGOAL:\n" + objective
    )
    try:
        if gateway_factory is not None:
            if not callable(gateway_factory):
                raise TypeError("gateway_factory must be callable")
            gateway = gateway_factory(selection, environ=env)
            turn = gateway.generate_agent_step(
                [
                    AgentMessage(role="system", content="You are a cautious project planner. Output strict JSON only."),
                    AgentMessage(role="user", content=prompt),
                ],
                tools=(),
                mode="تخطيط ومهام طويلة",
            )
            if getattr(turn, "tool_calls", ()):
                raise ValueError("planner must not return tool calls")
            content = str(getattr(turn, "content", "")).strip()
        else:
            # The production path uses the existing OpenRouter-compatible model
            # gateway directly. The model ID is taken only from deployment config,
            # must be explicitly free, and never falls back to another provider.
            model_name = selection[len(OPENROUTER_FREE_PREFIX):]
            if (not model_name.endswith(":free") or model_name == "explicit-model:free"):
                raise ValueError("planner model must be an explicit free-only OpenRouter model")
            from model_gateway import ModelGateway
            response = ModelGateway().generate(
                prompt=prompt,
                system_prompt="You are a cautious project planner. Output strict JSON only.",
                provider="openrouter",
                api_key=str(env.get("OPENROUTER_API_KEY", "")).strip() or None,
                model_name=model_name,
                temperature=0.1,
                timeout=25.0,
                max_retries=1,
            )
            if not isinstance(response, dict) or response.get("ok") is not True or response.get("is_mock") is not False:
                raise ValueError("free planner model request did not return a live provider response")
            content = str(response.get("text", "")).strip()
        if content.startswith("```"):
            content = content.split("\n", 1)[-1]
            if content.endswith("```"):
                content = content[:-3].strip()
            if content.lower().startswith("json"):
                content = content[4:].strip()
        steps = _normalize_model_plan(json.loads(content))
        # Validate the encoded payload size before accepting the remote plan.
        encode_goal("planner-validation", objective, steps, planner_strategy="openrouter_free")
        return steps, "openrouter_free"
    except Exception:
        # No paid fallback: invalid/unavailable free planning falls back locally.
        return fallback, "deterministic_fallback"


def encode_goal(goal_id: str, objective: str, steps: list[Any] | None = None,
                planner_strategy: str = "explicit") -> str:
    if not isinstance(goal_id, str) or not goal_id.strip():
        raise ValueError("goal_id is required")
    if not isinstance(objective, str) or not objective.strip() or len(objective) > 2000:
        raise ValueError("objective must be 1-2000 characters")
    if steps is None:
        steps = decompose_goal(objective)
    if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        raise ValueError("steps must contain 1-20 items")
    if planner_strategy not in {"explicit", "deterministic", "deterministic_fallback", "openrouter_free"}:
        raise ValueError("planner strategy is invalid")
    normalized: list[Any] = []
    if all(isinstance(step, str) for step in steps):
        for step in steps:
            if not step.strip() or len(step.strip()) > 1000:
                raise ValueError("each step must contain 1-1000 characters")
            normalized.append(step.strip())
    elif all(isinstance(step, dict) for step in steps):
        seen: set[str] = set()
        for step in steps:
            if set(step) not in (
                {"id", "objective", "depends_on"},
                {"id", "objective", "depends_on", "skill_id"},
            ):
                raise ValueError("DAG step schema is invalid")
            step_id, step_objective, dependencies = step["id"], step["objective"], step["depends_on"]
            skill_id = step.get("skill_id")
            if skill_id is not None:
                if not isinstance(skill_id, str) or SkillRegistry().get(skill_id) is None:
                    raise ValueError("DAG specialist skill_id is not in the trusted skill registry")
            if (not isinstance(step_id, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", step_id)
                    or step_id in seen):
                raise ValueError("DAG step ID is invalid or duplicated")
            if not isinstance(step_objective, str) or not step_objective.strip() or len(step_objective.strip()) > 1000:
                raise ValueError("DAG step objective is invalid")
            if (not isinstance(dependencies, list) or any(not isinstance(dep, str) or dep not in seen for dep in dependencies)
                    or len(set(dependencies)) != len(dependencies)):
                raise ValueError("DAG dependencies must reference earlier steps")
            normalized_step = {"id": step_id, "objective": step_objective.strip(),
                               "depends_on": list(dependencies)}
            if skill_id is not None:
                normalized_step["skill_id"] = skill_id
            normalized.append(normalized_step)
            seen.add(step_id)
    else:
        raise ValueError("steps must be uniformly strings or DAG step objects")
    encoded = json.dumps(
        {"goal_id": goal_id, "objective": objective.strip(), "steps": normalized,
         "planner_strategy": planner_strategy},
        ensure_ascii=False, separators=(",", ":"), sort_keys=True,
    )
    if len(encoded) > 3900:
        raise ValueError("encoded goal exceeds the planning engine objective limit")
    return encoded


def resolve_specialist_task_type(task_type: str, *, environ: Mapping[str, str] | None = None) -> str:
    """Normalize planner routes to unapproved ai.task routes; approval is a separate operation."""
    if not isinstance(task_type, str) or not (
        task_type == "ai.task"
        or (task_type.startswith("ai.task.") and len(task_type) > len("ai.task."))
    ):
        raise ValueError("task type must use the ai.task namespace")
    env = os.environ if environ is None else environ
    backend = str(env.get("GEOLINK_PROVIDER_APPROVAL_BACKEND", "none")).strip().lower()
    if backend not in {"none", "postgresql"}:
        raise ValueError("GEOLINK_PROVIDER_APPROVAL_BACKEND must be none or postgresql")

    # A planner must never create an approved route. The only supported promotion
    # is the task-scoped admin operation, which writes the approval row first and
    # then moves one queued generic task to the worker's approved route.
    approved_prefix = "ai.task.approved.openrouter"
    if task_type == approved_prefix:
        return "ai.task"
    if task_type.startswith(approved_prefix + "."):
        suffix = task_type[len(approved_prefix) + 1:]
        # Older persisted routes could contain the complete ai.task namespace
        # after the approval prefix. Strip that nested namespace exactly once.
        if suffix.startswith("ai.task."):
            suffix = suffix[len("ai.task."):]
        if suffix == "ai.task" or not suffix or suffix.startswith("ai.task.") or suffix.startswith("approved.openrouter."):
            raise ValueError("approved task route is not canonicalizable")
        return "ai.task." + suffix
    if task_type.startswith("ai.task.approved."):
        raise ValueError("approved task route is not canonicalizable")
    return task_type


def resolve_registered_worker_id(task_type: str, registry: SkillRegistry | None = None) -> str:
    """Rebind persisted routes to the current trusted worker registry."""
    if not isinstance(task_type, str) or not task_type.strip():
        raise ValueError("task_type is required for worker resolution")
    if task_type == resolve_specialist_task_type("ai.task"):
        return PLANNER_WORKER_ID
    catalog = registry or SkillRegistry()
    for skill in catalog.list_skills():
        if resolve_specialist_task_type(skill["task_type"]) == task_type:
            return skill["worker_id"]
    raise ValueError("previous plan task route has no trusted worker")


def build_goal_steps(encoded_objective: str, context: dict[str, Any]) -> tuple[TeamPlanStep, ...]:
    """Build a bounded sequential DAG; the planner never trusts model-generated routes."""
    try:
        data = json.loads(encoded_objective)
    except (TypeError, json.JSONDecodeError):
        raise ValueError("persisted cloud goal payload is invalid") from None
    if not isinstance(data, dict) or set(data) not in ({"goal_id", "objective", "steps"}, {"goal_id", "objective", "steps", "planner_strategy"}):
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
        current_skill_registry = SkillRegistry()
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
            resolved_task_type = resolve_specialist_task_type(task_type)
            resolved_worker_id = resolve_registered_worker_id(
                resolved_task_type, current_skill_registry,
            )
            request = preserved_payload["task_request"]
            request["task_type"] = resolved_task_type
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
                step_id=step_id, worker_id=resolved_worker_id, task_type=resolved_task_type,
                payload=preserved_payload, depends_on=tuple(depends_on),
            ))
        return tuple(revised)

    result: list[TeamPlanStep] = []
    previous_step_id: str | None = None
    seen_step_ids: set[str] = set()
    planner_strategy = data.get("planner_strategy", "legacy")
    for index, item in enumerate(steps, start=1):
        if isinstance(item, str):
            step_id = f"step_{index:02d}"
            objective = item
            dependencies = (previous_step_id,) if previous_step_id else ()
        elif isinstance(item, dict) and set(item) in (
            {"id", "objective", "depends_on"},
            {"id", "objective", "depends_on", "skill_id"},
        ):
            step_id = item["id"]
            objective = item["objective"]
            dependencies = tuple(item["depends_on"])
            if any(not isinstance(dep, str) or dep not in seen_step_ids for dep in dependencies):
                raise ValueError("DAG dependencies must reference earlier steps")
        else:
            raise ValueError("persisted goal step is invalid")
        if (not isinstance(step_id, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", step_id)
                or step_id in seen_step_ids or not isinstance(objective, str) or not objective.strip()):
            raise ValueError("persisted goal step ID or objective is invalid")
        task_id = f"{goal_id}-step-{index:02d}" if isinstance(item, str) else f"{goal_id}-step-{step_id}"
        specialist = None
        if str(goal_id).startswith("geolink-institution-"):
            explicit_skill_id = item.get("skill_id") if isinstance(item, dict) else None
            if explicit_skill_id is not None:
                specialist = SkillRegistry().get(explicit_skill_id)
                if specialist is None:
                    raise ValueError("persisted specialist skill_id is not in the trusted skill registry")
            else:
                specialist = route_specialist(objective)
        elif isinstance(item, dict) and "skill_id" in item:
            raise ValueError("explicit specialist routing is reserved for institutional goals")
        selected_task_type = resolve_specialist_task_type(specialist.task_type if specialist is not None else "ai.task")
        selected_worker_id = specialist.worker_id if specialist is not None else PLANNER_WORKER_ID
        request = TaskRequest(
            task_id=task_id,
            task_type=selected_task_type,
            objective=objective,
            preferred_provider=None,
            idempotency_key=task_id,
            metadata={
                "source": "cloud_continuous_planner",
                "goal_id": goal_id,
                "step_id": step_id,
                "step_index": index,
                "planner_strategy": planner_strategy,
                "skill_id": specialist.skill_id if specialist is not None else "general",
            },
        )
        result.append(TeamPlanStep(
            step_id=step_id,
            worker_id=selected_worker_id,
            task_type=selected_task_type,
            payload={"task_request": request.to_dict()},
            depends_on=dependencies,
        ))
        previous_step_id = step_id
        seen_step_ids.add(step_id)
    return tuple(result)


def process_goal_requests(queue: Any, engine: ContinuousPlanningEngine, *,
                          builder=build_goal_steps, limit: int = 10,
                          worker_id: str | None = None, environ: Mapping[str, str] | None = None,
                          gateway_factory: Any | None = None,
                          executive_store: Any | None = None) -> dict[str, int]:
    """Consume durable chat goal requests and persist idempotent multi-step plans."""
    if not callable(getattr(queue, "claim_next", None)) or not callable(getattr(queue, "complete", None)) or not callable(getattr(queue, "fail", None)):
        raise TypeError("goal intake requires a lease-based durable queue")
    if not callable(builder) or isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("builder and bounded request limit are required")
    if executive_store is not None and (
        not callable(getattr(executive_store, "get_cycle", None))
        or not callable(getattr(executive_store, "record_cycle", None))
    ):
        raise TypeError("executive_store must implement get_cycle and record_cycle")
    owner = worker_id or ("cloud-planner-intake-" + socket.gethostname())
    claimed = created = failed = 0
    for _ in range(limit):
        job = queue.claim_next(owner, lease_seconds=90, task_types=("planner.goal.request",))
        if job is None:
            break
        claimed += 1
        token = job.get("lease_token")
        lease_lost = threading.Event()
        stop_heartbeat = threading.Event()
        heartbeat_thread = None
        heartbeat = getattr(queue, "heartbeat", None)
        if callable(heartbeat) and token:
            def renew_goal_request_lease() -> None:
                while not stop_heartbeat.wait(GOAL_REQUEST_HEARTBEAT_INTERVAL_SECONDS):
                    try:
                        renewed = heartbeat(
                            job["id"], owner, lease_seconds=GOAL_REQUEST_LEASE_SECONDS,
                            lease_token=token,
                        )
                    except Exception:
                        renewed = False
                    if not renewed:
                        lease_lost.set()
                        return

            heartbeat_thread = threading.Thread(
                target=renew_goal_request_lease,
                name=f"geolink-goal-intake-lease-{str(job.get('id', 'job'))[:8]}",
                daemon=True,
            )
            heartbeat_thread.start()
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

            # A bounded recent-goals listing is not an identity lookup: an older goal
            # may have been committed before a crash but no longer appear in that page.
            # Read by the durable primary key so replay recovery remains correct at scale.
            try:
                result = engine.get_goal(goal_id)
            except PlanningError as exc:
                if str(exc) != "goal was not found":
                    raise
                result = None

            if result is not None:
                # The planning engine persists the encoded planner envelope as its
                # objective field. Compare the original user objective and goal ID
                # inside that envelope; comparing the raw field to the chat text
                # incorrectly rejects every replay after a crash before queue ack.
                persisted = result.get("objective")
                try:
                    persisted_data = json.loads(persisted)
                except (TypeError, json.JSONDecodeError):
                    raise ValueError("persisted goal cannot be validated for replay") from None
                if (not isinstance(persisted_data, dict)
                        or persisted_data.get("goal_id") != goal_id
                        or persisted_data.get("objective") != objective.strip()):
                    raise ValueError("goal ID already belongs to a different objective")
            else:
                steps, strategy = select_goal_plan(objective, environ=environ, gateway_factory=gateway_factory)
                encoded = encode_goal(goal_id, objective, steps, planner_strategy=strategy)
                result = engine.create_goal(goal_id, encoded, PLANNER_TEAM_ID, builder)
            if executive_store is not None:
                from executive_management import ExecutiveManagementKernel
                cycle_id = "goal-intake-" + goal_id
                existing_cycle = executive_store.get_cycle(cycle_id)
                if existing_cycle is not None:
                    persisted_cycle = existing_cycle.get("cycle")
                    if (
                        not isinstance(persisted_cycle, dict)
                        or persisted_cycle.get("directive") != objective.strip()
                    ):
                        raise ValueError("executive cycle ID already belongs to a different directive")
                else:
                    cycle = ExecutiveManagementKernel().plan_cycle(objective.strip())
                    executive_store.record_cycle(cycle_id, asdict(cycle))

            if lease_lost.is_set():
                raise RuntimeError("goal request lease was lost before acknowledgement")
            queue.complete(job["id"], owner, {
                "goal_id": goal_id, "status": result.get("status", "accepted"),
                "plan_revision": result.get("revision"), "step_count": len(result.get("steps", [])),
            }, lease_token=token)
            created += 1
        except Exception as exc:
            failed += 1
            # A stale intake owner must never fail/requeue a job after another
            # planner has reclaimed it. The durable goal is safe to replay by ID.
            if not lease_lost.is_set():
                try:
                    queue.fail(
                        job["id"], owner, f"goal request failed: {type(exc).__name__}",
                        retry_delay_seconds=5, retryable=not isinstance(exc, (ValueError, TypeError)),
                        lease_token=token,
                    )
                except Exception:
                    pass
        finally:
            stop_heartbeat.set()
            if heartbeat_thread is not None:
                heartbeat_thread.join(timeout=max(1.0, GOAL_REQUEST_HEARTBEAT_INTERVAL_SECONDS * 2))
    return {"claimed": claimed, "created": created, "failed": failed}


def process_goal_intake_or_raise(queue: Any, engine: ContinuousPlanningEngine, *,
                                builder=build_goal_steps, limit: int = 1,
                                executive_store: Any | None = None) -> dict[str, int]:
    """Surface failed intake leases to the planner health result and process exit code."""
    result = process_goal_requests(
        queue, engine, builder=builder, limit=limit, executive_store=executive_store,
    )
    if result.get("failed", 0):
        raise RuntimeError(f"{result['failed']} durable goal request(s) failed intake")
    return result


def build_runtime(database_url: str | None = None):
    url = (database_url or os.getenv("GEOLINK_DATABASE_URL", "")).strip()
    if not url:
        raise ValueError("GEOLINK_DATABASE_URL is required for the cloud planner")
    url = normalize_postgres_database_url(url)
    queue = PostgreSQLTaskQueue(url, initialize=False)
    workers = WorkerRegistry()
    # The planner needs the trusted route definition, not a second execution handler.
    workers.register(
        WorkerDefinition(
            PLANNER_WORKER_ID, "GeoLink cloud model worker", "general",
            (resolve_specialist_task_type("ai.task"),),
            capabilities=("durable-background-task",), model_provider="mock",
        ),
        lambda payload, context: {"scheduled": True},
    )
    skill_registry = SkillRegistry()
    team_worker_ids = [PLANNER_WORKER_ID]
    role_map = {"planner": "planner", "researcher": "researcher", "coder": "coder",
                "tester": "tester", "reviewer": "reviewer", "architect": "architect",
                "integrator": "integrator", "diagnostician": "diagnostician"}
    for skill in skill_registry.list_skills():
        worker_id = skill["worker_id"]
        resolved_task_type = resolve_specialist_task_type(skill["task_type"])
        workers.register(
            WorkerDefinition(worker_id, skill["name"], role_map.get(skill["role"], "general"),
                             (resolved_task_type,), capabilities=("specialist-skill", skill["skill_id"]),
                             model_provider="mock"),
            lambda payload, context: {"scheduled": True, "specialist": context.definition.worker_id},
        )
        team_worker_ids.append(worker_id)
    manager = AgentTeamManager(workers, queue)
    manager.register_team(TeamDefinition(
        PLANNER_TEAM_ID, "GeoLink specialist cloud team", tuple(team_worker_ids),
        "Dependency-aware specialist tasks dispatched to the shared PostgreSQL queue.",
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



def run_institutional_training_cycle_for_planner(
    cycle_number: int, *, ledger: Any | None = None,
) -> dict[str, Any]:
    """Run a local drill and optionally persist its report in the separate learning ledger."""
    if isinstance(cycle_number, bool) or not isinstance(cycle_number, int) or cycle_number < 1:
        raise ValueError("cycle_number must be a positive integer")
    from institutional_learning import run_institutional_training_cycle

    run_id = os.getenv("GITHUB_RUN_ID", "local")
    run_attempt = os.getenv("GITHUB_RUN_ATTEMPT", "1")
    cycle_id = f"planner-{run_id}-{run_attempt}-{cycle_number}"
    report = run_institutional_training_cycle(cycle_id=cycle_id)
    report["provenance"] = {
        "source": "cloud_planner_service",
        "run_id": run_id,
        "run_attempt": run_attempt,
        "cycle_number": cycle_number,
        "repository": os.getenv("GITHUB_REPOSITORY") or None,
        "head_sha": os.getenv("GITHUB_SHA") or None,
        "workflow": os.getenv("GITHUB_WORKFLOW") or None,
    }
    ledger_record = None
    if ledger is not None:
        if not callable(getattr(ledger, "record_cycle", None)):
            raise TypeError("learning ledger must implement record_cycle")
        ledger_record = ledger.record_cycle(cycle_id, report)
    _print_json({
        "event": "institutional_training_cycle",
        "report": report,
        "durable_ledger_record": ledger_record,
    })
    return report


def run_training_cycle_before_planning(cycle_number: int, *, ledger: Any | None = None) -> dict[str, Any] | None:
    """Keep local drills non-blocking, but fail closed when opted-in durable storage fails."""
    try:
        return run_institutional_training_cycle_for_planner(cycle_number, ledger=ledger)
    except Exception as exc:
        _print_json({
            "event": "institutional_training_cycle",
            "status": "needs_attention",
            "cycle_number": cycle_number,
            "error_type": type(exc).__name__,
        })
        if ledger is not None:
            raise RuntimeError("durable institutional learning ledger write failed") from exc
        return None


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
        executive_engine = None
        executive_store = None
        learning_ledger_engine = None
        learning_ledger = None
        if os.getenv("GEOLINK_ENABLE_EXECUTIVE_GOAL_INTAKE", "").strip().lower() in {"1", "true", "yes"}:
            database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
            if not database_url:
                raise ValueError("GEOLINK_DATABASE_URL is required for executive goal intake")
            from executive_management_store import ExecutiveManagementStore
            executive_engine = create_engine(
                normalize_postgres_database_url(database_url), pool_pre_ping=True, future=True,
            )
            executive_store = ExecutiveManagementStore(executive_engine)
        if os.getenv("GEOLINK_ENABLE_INSTITUTIONAL_LEARNING_LEDGER", "").strip().lower() in {"1", "true", "yes"}:
            database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
            if not database_url:
                raise ValueError("GEOLINK_DATABASE_URL is required for the institutional learning ledger")
            from institutional_learning_ledger import InstitutionalLearningLedger
            learning_ledger_engine = create_engine(
                normalize_postgres_database_url(database_url), pool_pre_ping=True, future=True,
            )
            # Read-only constructor: the operator must apply the explicit SQL migration first.
            learning_ledger = InstitutionalLearningLedger(learning_ledger_engine)
        training_cycle_number = 0

        def before_planning_cycle() -> None:
            nonlocal training_cycle_number
            training_cycle_number += 1
            run_training_cycle_before_planning(
                training_cycle_number, ledger=learning_ledger,
            )
            process_goal_intake_or_raise(
                queue, engine, builder=build_goal_steps, limit=1,
                executive_store=executive_store,
            )

        service = PlanningService(
            engine, build_goal_steps, interval_seconds=interval,
            before_cycle=before_planning_cycle,
        )
        def stop_service(_signum: int, _frame: Any) -> None:
            service.request_stop()
        signal.signal(signal.SIGTERM, stop_service)
        signal.signal(signal.SIGINT, stop_service)
        try:
            outcome = service.run_forever(max_cycles=args.max_cycles)
            _print_json(outcome)
        finally:
            service.close()
            if executive_engine is not None:
                executive_engine.dispose()
            if learning_ledger_engine is not None:
                learning_ledger_engine.dispose()
        return 1 if int(outcome.get("errors", 0)) > 0 else 0
    finally:
        queue.close()


if __name__ == "__main__":
    raise SystemExit(main())
