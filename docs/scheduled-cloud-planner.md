# Bounded scheduled PostgreSQL planner

This workflow is a low-cost periodic planner runner for deployments that do not have
an always-on application server. GitHub Actions starts one bounded session every five
minutes. Each session consumes at most one pending `planner.goal.request`, persists
its plan in PostgreSQL, and advances eligible plans for one cycle.

## Explicit opt-in

The workflow safely skips unless both are configured:

- Repository variable `GEOLINK_ENABLE_CLOUD_PLANNER=true`.
- Repository secret `GEOLINK_DATABASE_URL` pointing to the shared PostgreSQL database
  used by the chat intake and worker services.

No credentials are created or modified by this workflow. The secret-bearing job is
restricted to `refs/heads/main`; unmerged branches cannot access the database secret.

## Planning model policy

Without `GEOLINK_PLANNER_MODEL`, the planner uses deterministic, dependency-ordered
planning and makes no model API call.

To opt into model-assisted planning, set repository variable
`GEOLINK_PLANNER_MODEL` to a concrete OpenRouter free-model ID ending in `:free`
(for example, `openai/gpt-oss-20b:free`) and add the repository secret
`OPENROUTER_API_KEY`. The workflow passes it to the planner as
`openrouter/<model-id>`. The planner calls only OpenRouter and the selected
`:free` model, with one HTTP attempt and no cross-provider or paid fallback.
A missing key or invalid model configuration fails closed.

The model proposes only step IDs, objectives and dependencies. GeoLink validates the
DAG before persistence; the model cannot choose workers, providers, secrets or
external side effects. If the free-model request fails or returns invalid JSON, the
planner records a deterministic fallback plan rather than trying a paid provider.

## Failure isolation

The planner workflow must not preflight or require executive-management tables. The planner's optional goal-intake-to-executive-cycle bridge is separately gated by `GEOLINK_ENABLE_EXECUTIVE_GOAL_INTAKE`; it must not inherit `GEOLINK_ENABLE_EXECUTIVE_SUPERVISOR`. Leave that separate flag unset until the executive schema migration has been applied and verified.
Planner intake, durable planning, and queue advancement are independent services;
a missing executive schema must not prevent the planner from running. The separate
`executive-supervisor.yml` workflow owns the executive schema preflight and fails
closed before recording or executing a supervision cycle. Apply the reviewed
executive migrations through the guarded operator-only workflow; do not weaken the
supervisor's own preflight to restore planner availability.

## Operational limits

- This is periodic execution, not a continuously running daemon.
- Each run processes at most one pending goal request and advances one planner cycle.
- GitHub may delay scheduled runs during platform load.
- The planner persists state and leases in PostgreSQL, so a later runner can resume.
- Worker execution is a separate workflow. Plans may wait in the shared queue until a
  governed worker claims them; every model task still needs its own task-scoped approval.
- For true continuous operation, use `docker-compose.planner.yml` on a persistent host.
