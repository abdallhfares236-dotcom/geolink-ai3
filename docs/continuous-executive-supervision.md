# Continuous Executive Supervision

This layer adds a bounded, recurring observe-diagnose-plan-persist cycle to the executive kernel.

## Database prerequisite

Apply `migrations/20261223_executive_management.sql` before enabling the scheduled supervisor. The supervisor itself does not create or alter the executive tables. Keep `GEOLINK_ENABLE_EXECUTIVE_SUPERVISOR` disabled until the migration and read-only telemetry permissions are verified.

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
