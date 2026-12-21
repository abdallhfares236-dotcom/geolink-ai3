# Scheduled free-model cloud worker

This workflow provides bounded, periodic worker sessions on GitHub-hosted runners. It is
not a continuously running service: scheduled sessions start every 5 minutes, offset by two minutes after the planner's five-minute cycle and stop
after the configured task or runtime limit. Use the Docker worker service for a genuinely
long-lived process on an independently hosted machine.

## Explicit opt-in

The workflow safely skips unless all three are configured:

- Repository variable `GEOLINK_ENABLE_FREE_MODEL_WORKER=true`.
- Repository secret `GEOLINK_DATABASE_URL` pointing to the same PostgreSQL database
  used by the web app and planner.
- Repository secret `OPENROUTER_API_KEY`.

No secret is created or changed by this workflow. Configure them in GitHub repository
Settings only when ready to enable this worker. GitHub activates scheduled workflows only
from the repository's default branch, so the 15-minute schedule becomes active only after
this change is reviewed and merged there. For a manual run, select the `main` branch
so the secret-bearing job is not skipped.

## Execution policy

The runner is pinned to the OpenRouter worker path and the PostgreSQL task-scoped
provider-approval resolver. It does not accept approval metadata from task payloads.
The worker's resolver must find a valid approval for the exact task and allowed free
model. If a task omits its model identifier, the worker may use the approval's sole
allowlisted model; it never chooses from an untrusted task hint. Both environment-wide
free and paid call flags remain false; mock cloud execution is also disabled. Paid
providers are not routed by this workflow.

Grant approvals before enabling this worker for a queue containing real tasks. A task
without a matching approval is rejected before any provider request and recorded as
failed; it is not silently executed with a default model. Do not opt in while the queue
contains tasks that have not yet been approved.

Scheduled polls process at most one approved task and stop after 120 seconds, limiting idle runner use while keeping the queue checked every 5 minutes. Manual dispatch retains the operator-selected limits (default: five tasks or 300 seconds; selectable up to ten tasks or 600 seconds). A task without a valid task-scoped approval is rejected by the worker's provider policy.

## Operational limits

- GitHub Actions starts a new ephemeral runner for each scheduled session.
- This is periodic execution, not a 24/7 process; a task may wait until the next run.
- GitHub scheduled workflows can be delayed during platform load.
- PostgreSQL is the shared durable queue and approval source; runner-local usage
  telemetry is ephemeral.
- External inference still depends on OpenRouter availability and its free-model
  rate limits. No paid fallback is configured.
- Disable the worker by setting `GEOLINK_ENABLE_FREE_MODEL_WORKER=false` or removing
  the required secrets.
