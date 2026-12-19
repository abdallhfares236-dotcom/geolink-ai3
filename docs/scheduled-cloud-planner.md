# Bounded scheduled PostgreSQL planner

This workflow is a low-cost, periodic planner runner for deployments that do not have
an always-on application server. GitHub Actions starts one bounded session every five
minutes. Each session consumes at most one pending `planner.goal.request`, persists
its plan in PostgreSQL, and advances the currently eligible plans for one cycle.

## Explicit opt-in

The workflow safely skips unless:

- Repository variable `GEOLINK_ENABLE_CLOUD_PLANNER=true`.
- Repository secret `GEOLINK_DATABASE_URL` points to the shared PostgreSQL database
  used by the chat intake and worker services.

No credentials are created or modified by this workflow. Scheduled workflows become
active only after this file is merged into the repository's default branch. The job is
restricted to `refs/heads/main`; unmerged branch runs cannot access the secrets.

## Planning model policy

Without `GEOLINK_PLANNER_MODEL`, the planner uses its deterministic, dependency-ordered
fallback and makes no model API call.

To opt into free-model planning, set `GEOLINK_PLANNER_MODEL` to a model ID ending in
`:free` (for example, `openai/gpt-oss-20b:free`) and configure the
`OPENROUTER_API_KEY` secret. The workflow then enables only the OpenRouter provider
for this planning request. It rejects non-free model IDs and missing credentials.
Paid model calls are always disabled, and provider failure falls back to deterministic
planning rather than a paid provider.

A model proposes only step IDs, objectives and dependencies. GeoLink validates the DAG
before persistence; the model cannot select workers, providers, secrets or side effects.

## Operational limits

- This is periodic execution, not a continuously running daemon.
- Each run performs one planner cycle and has a ten-minute hard timeout. The Actions run summary reports cycles, processed/completed/blocked goals and errors.
- GitHub may delay scheduled runs during periods of platform load.
- The planner persists state and leases in PostgreSQL, so a later runner can resume.
- Worker execution is a separate service/workflow. A plan may wait in the shared queue
  until a governed worker claims it; every task still needs its configured task-scoped
  provider approval before model execution.
- For true continuous operation, use `docker-compose.planner.yml` on a persistent host.
