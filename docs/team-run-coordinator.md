# Team Run Coordinator

`TeamRunCoordinator` connects `AgentTeamManager` to the durable `SQLiteTaskQueue`.

## Why it exists

The team planner can describe dependencies, but a caller-supplied list of completed step IDs is not proof that work ran. The coordinator removes that trust boundary: it persists the plan and each step-to-job mapping, then unlocks dependent steps only after reading the corresponding queue record and verifying `status == "completed"`.

## Basic use

```python
from team_run_coordinator import TeamRunCoordinator

coordinator = TeamRunCoordinator(team_manager)
plan = team_manager.create_plan("core-team", "release-001", steps)
report = coordinator.submit(plan)

# Call after workers run, after a process restart, or from a scheduler tick.
report = coordinator.refresh("core-team", "release-001")
```

The same team/run pair is idempotent. Reusing a run ID with a different plan is rejected. A new coordinator instance can recover persisted plans and mappings from the same SQLite database.

## State interpretation

- `queued` / `running`: the mapped queue job exists but is not complete.
- `completed`: the queue record itself reports completion.
- `failed`: the queue record failed; dependent steps remain blocked.
- `waiting`: dependencies have not all completed.
- `blocked`: at least one dependency failed or its mapped job disappeared.
- `pending`: a dependency-ready step has not yet been enqueued.

## Boundaries

- SQLite is a single-host persistence mechanism, not a distributed database or multi-region scheduler.
- Workers remain trusted in-process Python callables; this coordinator is not a code sandbox.
- The coordinator does not invoke models, estimate provider costs, authorize paid calls, or perform deployments.
- A scheduler must call `refresh` periodically and workers must actually process queued jobs. The coordinator does not run continuously in the background.
- Keep secrets out of task payloads. Use deployment environment variables or a secret manager for credentials.
