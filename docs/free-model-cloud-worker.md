# Scheduled free-model cloud worker

This workflow provides bounded, periodic worker sessions on GitHub-hosted runners. It is
not a continuously running service: scheduled sessions start every 15 minutes and stop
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
this change is reviewed and merged there. A workflow-dispatch run can be used for a
manual check when the workflow is available on the selected branch.

## Execution policy

The runner is pinned to the OpenRouter worker path and the PostgreSQL task-scoped
provider-approval resolver. It does not accept approval metadata from task payloads.
The worker's resolver must find a valid approval for the exact task and allowed free
model. Both environment-wide free and paid call flags remain false; mock cloud execution
is also disabled. Paid providers are not routed by this workflow.

The default session processes at most five tasks or runs for at most 300 seconds.
Manual dispatch can select smaller or larger bounded limits. A task without a valid
task-scoped approval is rejected by the worker's provider policy.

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
