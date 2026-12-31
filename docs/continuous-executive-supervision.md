# Continuous Executive Supervision

This layer adds a bounded, recurring observe-diagnose-plan-persist cycle to the executive kernel.

## Database prerequisite

Apply `migrations/20261223_executive_management.sql` before enabling the scheduled supervisor. The supervisor itself does not create or alter executive tables. The workflow runs `python -m scripts.postgres_schema_preflight` before supervision and fails closed if any enabled component is missing required tables or columns. Keep `GEOLINK_ENABLE_EXECUTIVE_SUPERVISOR` disabled until the migration and permissions are verified.

The runtime role needs `SELECT` on the telemetry tables it observes (`geolink_jobs`, `geolink_worker_presence` when enabled, and `geolink_agent_evaluation_evidence`) plus `SELECT` and `INSERT` on `geolink_executive_cycles`, `geolink_workforce_proposals`, and `geolink_executive_dispatches`. It does not need schema-owner DDL privileges. Apply migrations separately with an authorized schema-owner role.

## Execution

- GitHub Actions invokes the supervisor every six hours (and supports manual dispatch).
- The job checks out `main`, reads GitHub Actions telemetry with the workflow token, and reads task/lease telemetry from the configured PostgreSQL queue.
- Diagnostics are converted only when a known finding code and concrete evidence are present.
- The executive cycle and proposed logical specialist roles are persisted through the same PostgreSQL engine used by the durable queue.
- Replays use the workflow run ID and are idempotent. A repeated ID with changed content is rejected by the durable store.

## Enablement

After reviewing and merging the pull request, configure repository Actions variables/secrets:

- Variable `GEOLINK_ENABLE_EXECUTIVE_SUPERVISOR=true`
- Secret `GEOLINK_DATABASE_URL` pointing to the shared PostgreSQL database
- The built-in workflow token receives read-only Actions permission.

The workflow is intentionally disabled until the variable is enabled. It does not require paid model calls.

## Authority and limitations

The supervisor is a bounded scheduled process, not a permanently resident daemon. It does not automatically activate staff, create credentials, alter provider approvals, spend money, install packages, deploy, merge, or write to `main`. It records proposed work and escalations. Real worker execution still requires a separate approved worker runtime and task-level authorization. Missing telemetry is recorded as a gap, not interpreted as a healthy system.

## Controlled dispatch

`GEOLINK_ENABLE_EXECUTIVE_DISPATCH` is a separate opt-in, disabled by default. It is blocked unless `GEOLINK_ENABLE_CLOUD_PLANNER=true`. When both are enabled, the supervisor submits its bounded work items as an idempotent goal to the existing PostgreSQL continuous planner, routing each step through the trusted specialist registry. This stage only enqueues durable tasks: it does not make model calls, start worker processes, approve provider access, or authorize spending. Actual execution still depends on a separately running worker service and its task-scoped provider/budget approvals.

## Provider-approval backend and route ownership

The scheduled planner and executive dispatch share `GEOLINK_PROVIDER_APPROVAL_BACKEND` with the worker deployment. When `GEOLINK_ENABLE_FREE_MODEL_WORKER=true`, the workflow defaults this backend to `postgresql` unless an explicit repository variable overrides it. This selects the PostgreSQL task-scoped approval lookup/validation path; **it does not promote planner-created tasks or grant approvals**.

The planner always emits generic, unapproved `ai.task[.<specialist>]` routes, regardless of whether the backend is `none` or `postgresql`, and regardless of whether the free worker is enabled. Only the authenticated task-scoped approval-admin operation may persist an approval bound to one exact task ID/provider/model and then promote that queued task to `ai.task.approved.openrouter.*`. The worker claims only those approved routes. Generic tasks remain queued until explicitly approved; do not infer authorization from the backend setting or workflow configuration.

Keep the backend setting aligned across planner, supervisor, and worker so they use the same approval store. Alignment is not approval.

## Worker presence

The scheduled free-model worker verifies the worker-presence migration before claiming approved work and enables `GEOLINK_WORKER_PRESENCE_ENABLED=true` with a 30-second heartbeat and 90-second lease. A worker process reports online only while its session is alive; graceful exit marks it offline, and a crash is detected by lease expiry. An idle scheduled worker with an empty queue is not treated as an outage.
