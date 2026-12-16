# GeoLink Agent Team Manager

## Purpose

`agent_team_manager.py` defines named teams from explicitly registered workers and validates dependency-aware task plans. It releases only the steps whose declared dependencies have been reported completed.

## Components

- `TeamDefinition`: stable team ID, display name, worker membership, and description.
- `TeamPlanStep`: step ID, member worker, supported task type, JSON payload, and prior dependencies.
- `TeamPlan`: immutable plan identity and ordered steps.
- `AgentTeamManager`: validates membership and worker routes, then enqueues ready steps.

## Safe execution model

- Team membership can include only workers already registered with `WorkerRegistry`.
- Each step must target a worker that is a member and explicitly handles its task type.
- Dependencies must refer to earlier steps, preventing cycles and forward references.
- Only steps whose dependencies are listed in `completed_step_ids` are enqueued.
- Queue idempotency keys prevent duplicate job creation when a scheduler repeats a release request.
- The caller/scheduler must obtain and verify actual completed job results before adding a step ID to `completed_step_ids`. The manager does not trust model claims or infer completion.
- Worker handlers remain trusted application code running in-process; this is not a sandbox, distributed scheduler, or autonomous model agent.
- Do not store credentials or secrets in task payloads/results.

## Example

```python
from agent_team_manager import AgentTeamManager, TeamDefinition, TeamPlanStep

manager = AgentTeamManager(worker_registry, task_queue)
manager.register_team(TeamDefinition(
    "delivery-team", "Delivery team", ("planner-1", "researcher-1", "reviewer-1")
))
plan = manager.create_plan("delivery-team", "project-001", [
    TeamPlanStep("plan", "planner-1", "plan", {"goal": "map the task"}),
    TeamPlanStep("research", "researcher-1", "research", {"topic": "options"}, ("plan",)),
    TeamPlanStep("review", "reviewer-1", "review", {"artifact": "research"}, ("research",)),
])
manager.enqueue_ready_steps(plan)
```

The example queues only the planning step. After the scheduler verifies that step's job is completed, it calls `enqueue_ready_steps(plan, completed_step_ids=("plan",))` to release the research step.
