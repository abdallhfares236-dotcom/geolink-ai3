# Background Application Composition

`background_application.py` is the application composition root. It wires an already
configured `WorkerService` to the registered team manager, strict `ModelPlanBuilder`,
persistent `ContinuousPlanningEngine`, repeating `PlanningService`, and
`BackgroundRuntime`.

## Constructing the application

The deployment must build the worker service first so its task handlers, provider
policy, queue backend, and any budget/approval dependencies are explicit. Then
provide a trusted team definition and a trusted plan generator:

```python
from agent_team_manager import TeamDefinition
from background_application import build_background_application
from worker_service import build_default_service

worker_service = build_default_service()  # mock provider by default
app = build_background_application(
    worker_service,
    team=TeamDefinition(
        team_id="research-team",
        name="Research team",
        worker_ids=("geolink-model-worker",),
    ),
    plan_generator=trusted_plan_generator,
    planning_database_path="data/continuous_plans.sqlite3",
)
```

Submit long-running goals through `app.submit_goal(goal_id, objective)`. Query
`app.get_goal`, `app.list_goals`, and `app.health_snapshot`. Run the service
under a process manager by invoking `app.run_forever()`; on SIGTERM/SIGINT call
`app.request_stop()` from the deployment entrypoint.

## Trust boundaries

- The worker service must already contain trusted handlers. The composition root
  never imports code or handlers from goal payloads.
- The plan generator is injected by trusted application code. Model output is
  untrusted proposal data and is parsed as strict JSON.
- Every proposed worker ID, task type, and dependency is revalidated against the
  registered team before enqueue.
- Credential-like keys are rejected from plan payloads before persistence.
- Paid model calls remain governed by worker-level approvals and budget controls;
  this module does not turn them on.
- Use a durable PostgreSQL queue for multi-host workers. SQLite planning metadata
  remains single-planner/single-host until migrated to PostgreSQL.

This is a composition layer, not a hosted deployment. It does not provision compute,
a database server, TLS, monitoring infrastructure, or a process manager.
