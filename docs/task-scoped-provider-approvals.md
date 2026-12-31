# Task-scoped free-model approvals

The scheduled free-model worker is opt-in and does not execute a task unless the
PostgreSQL approval store returns a valid approval for that exact task ID, provider,
and model. The approval administration workflow is a separate manual action.

## Grant an approval

1. Ensure the goal has been accepted by the cloud planner and its task is still queued.
2. Open **Actions → GeoLink Task-Scoped Provider Approval Admin → Run workflow**.
3. Select the `main` branch and choose `grant`.
4. Enter the task ID, exact OpenRouter model ID ending in `:free`, a short reason,
   and the shortest practical TTL.
5. Confirm the run succeeded and record the approval ID from its summary.

For planner-created sequential steps, task IDs are deterministic:
- String step 1: `<goal_id>-step-01`.
- Explicit step ID: `<goal_id>-step-<step_id>`.
- Replanned step: `<goal_id>-r<revision>-<step_id>`.

The admin CLI verifies that the task exists in the PostgreSQL queue and is still
queued. It refuses tasks routed to a different provider or an explicit model that
does not match the requested approval. After the approval record is committed, a separate queue transaction promotes the
job and its nested task request to the `ai.task.approved.openrouter` route. These two
writes are not one atomic database transaction: if promotion fails, the admin attempts
to revoke the newly created approval. If that compensating revoke also fails, the
approval can remain as an orphaned record; it cannot make a generic queue task
claimable, but it requires operator reconciliation. Do not describe this flow as
atomic until both writes share one transaction. The free worker claims only that route, so
unapproved tasks remain queued and are not consumed or failed. The authenticated GitHub actor is recorded
as the approver; it cannot be supplied or spoofed through a workflow input.

This workflow grants only `openrouter` free-only approvals. It always sets
`allow_paid_calls=false`, requires an explicit model ending in `:free`, and stores
the reason and expiry in PostgreSQL. It does not call a model or execute the task.

## Revoke an approval

Run the same workflow on `main`, select `revoke`, provide the approval ID, task ID,
and a reason. Revocation is audited in PostgreSQL and demotes a still-queued task
back to the generic `ai.task` route so the free worker cannot claim it. On worker
startup, expired or revoked approval records are also reconciled back to the generic
route before any task claims. Revocation cannot interrupt a provider request that
was already in flight.

An approval record is unique per task ID. If it expires or is revoked, re-plan the
goal to create a new revision-specific task ID before granting a fresh approval.

## Enable the worker only after approval

The separate free-model worker remains disabled unless
`GEOLINK_ENABLE_FREE_MODEL_WORKER=true`, `GEOLINK_DATABASE_URL`, and
`OPENROUTER_API_KEY` are configured. Do not enable it while the queue contains
tasks that have not yet received matching approvals. Unapproved tasks remain on the generic queue route and are not claimed by the free worker.


## Database schema migration

Existing deployments may have `task_id VARCHAR(120)` from the earlier approval-store schema.
The worker and approval-admin runtime now open the store with schema initialization
disabled; they do not run `CREATE TABLE`, `ALTER TABLE`, or index DDL. Schema creation
and migration must be performed separately with a schema-owner deployment identity. Before approving task IDs up to 128 characters, an operator with an
authorized schema-owner role must apply
`migrations/20261222_provider_approval_task_id_128.sql` during a controlled maintenance
window. The approval-admin workflow checks the column width and fails closed with the
migration path when an existing schema has not been upgraded. A missing table is a hard preflight/runtime failure and must be provisioned through an
explicit schema-owner migration before enabling the worker or approval administration.


## Planner and approval boundary

The continuous planner always emits generic `ai.task[.<specialist>]` routes, even when the PostgreSQL provider-approval backend is enabled. It must never add the `ai.task.approved.openrouter` prefix itself. The task-scoped approval admin flow is the sole promotion path: it creates an unexpired approval bound to the exact task ID, verifies the selected explicit `:free` model, and only then promotes that one queued task to the approved OpenRouter route. The worker claims only approved routes. Replanning a failed task creates a new task ID and therefore requires a new approval; old approvals are never copied to replacement tasks.
