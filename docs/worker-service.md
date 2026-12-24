# GeoLink Background Worker Service

## What this adds

`worker_service.py` provides a long-running process that repeatedly polls the configured
durable queue (SQLite for one host or shared PostgreSQL for multiple hosts), dispatches registered trusted handlers, sleeps when the queue is empty,
backs off after infrastructure errors, and stops cleanly on SIGTERM/SIGINT.

The default executable is:

```bash
python -m worker_service
```

The default configuration uses the `mock` provider for local SQLite development and tests. A mock worker is refused on a shared PostgreSQL queue unless `GEOLINK_ALLOW_MOCK_CLOUD_TASKS=true` is explicitly set for a dedicated mock/test database. Never enable this flag on a production queue: mock output must not mark real work complete. The worker does not make paid API calls, install infrastructure, or start itself in the cloud. A real background worker exists only while this process is running on an available host.

## Default task contract

The built-in model worker registers one task route: `ai.task`. Enqueue a validated
`TaskRequest` in the `task_request` field:

```python
from ai_task_protocol import TaskRequest
from task_queue import SQLiteTaskQueue

queue = SQLiteTaskQueue("data/geolink_jobs.sqlite3")
request = TaskRequest(
    task_id="research-001",
    task_type="ai.task",
    objective="Prepare a research brief on durable agent orchestration",
    preferred_provider="mock",
)
queue.enqueue(
    "ai.task",
    {"task_request": request.to_dict()},
    idempotency_key=request.task_id,
)
```

The UI and worker must use the same backend. For multiple hosts, set `GEOLINK_QUEUE_BACKEND=postgresql` and the same `GEOLINK_DATABASE_URL` in the web and every worker process. PostgreSQL is shared across hosts; SQLite remains a single-host option and must not be shared over network filesystems.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `GEOLINK_QUEUE_BACKEND` | `sqlite` | `sqlite` or `postgresql`; no silent fallback |
| `GEOLINK_DATABASE_URL` | unset | Required for PostgreSQL queue mode |
| `GEOLINK_DB_PATH` | `data/geolink_jobs.sqlite3` | Persistent local SQLite queue path |
| `GEOLINK_USAGE_DB_PATH` | `data/geolink_usage.sqlite3` | Usage ledger |
| `GEOLINK_USAGE_BACKEND` | `sqlite` | `sqlite` or `postgresql`; PostgreSQL shares usage records across workers |
| `GEOLINK_USAGE_DATABASE_URL` | falls back to `GEOLINK_DATABASE_URL` | PostgreSQL usage-ledger URL; required when the backend is `postgresql` |
| `GEOLINK_WORKER_ID` | `geolink-model-worker` | Stable runtime worker identity |
| `GEOLINK_WORKER_CONCURRENCY` | `1` | Number of concurrent worker loops in this process (1-32) |
| `GEOLINK_WORKER_PROVIDER` | `mock` | Model provider selected by the trusted worker; Compose templates allow an explicit override |
| `GEOLINK_ALLOW_FREE_CALLS` | unset | Used only with static environment approval; keep false when using the PostgreSQL approval backend |
| `GEOLINK_PROVIDER_APPROVAL_BACKEND` | `none` | Set to `postgresql` to resolve task-scoped approvals from the shared PostgreSQL store (currently free-only OpenRouter) |
| `GEOLINK_PROVIDER_APPROVAL_ID` / `GEOLINK_PROVIDER_APPROVED_BY` / `GEOLINK_PROVIDER_APPROVAL_TASK_ID` | unset | Deployment-injected task-scoped approval metadata; never read from task payloads |
| `GEOLINK_APPROVED_PROVIDERS` / `GEOLINK_APPROVED_MODELS` | unset | Exact allowlists bound to the configured approval |
| `GEOLINK_ALLOW_MOCK_CLOUD_TASKS` | unset | Required `true` only for a dedicated PostgreSQL mock/test queue; prevents mock workers from claiming real shared cloud tasks |
| `GEOLINK_ALLOW_PAID_CALLS` | unset | Must be explicitly set to `true`/ `1` to permit paid providers |

Never put API keys in task payloads. Provider credentials belong in the host's secret
manager/environment (for Compose, pass them through environment variables or an untracked
`.env` file). The Compose worker templates default to `mock` but allow an explicit
provider override; all free/paid permissions remain disabled unless configured. The
static environment approval binds one exact task ID, not an open-ended worker fleet. Paid and free-only model calls remain denied by default. Paid workers require task-scoped trusted approvals, exact model allowlists, and the shared budget/quote/settlement dependencies. Do not enable provider execution until those controls are injected and reviewed.

## Operational limits

- One process handles one task at a time. Multiple worker processes and independent hosts can safely claim work from the shared PostgreSQL backend using database leases and `SKIP LOCKED`. SQLite remains single-host only.
- The dispatcher renews the current job lease while a handler is active. If the process
  dies, the lease expires and the task can be retried.
- Retries are at-least-once, not exactly-once. Handlers that perform external side
  effects must use idempotency keys and reconcile uncertain outcomes.
- A running model HTTP request cannot yet be forcibly cancelled at its task deadline.
- The service does not create cloud compute, persistent disks, credentials, or network
  access. Use the Compose deployment templates in `docs/persistent-cloud-runtime.md`,
  or a bounded GitHub Actions worker when a persistent PostgreSQL URL is configured.
- This worker runs only the registered model-task handler. It does not execute arbitrary
  generated code, commit to GitHub, or bypass tool approvals.

## Verification

`test_worker_service.py` exercises continuous polling, bounded test runs, graceful
stop requests, safe error reporting, and a complete mock-mode model task through the
real queue/dispatcher path.


## Bounded cloud-runner mode

For a deliberately launched ephemeral worker session, use a small bounded slice:

```bash
GEOLINK_QUEUE_BACKEND=postgresql python -m worker_service --max-tasks 1 --max-runtime-seconds 45
```

The runtime limit is checked between dispatches so an active task is not abandoned in
the middle of its handler. The persistent Docker service omits both flags and runs until
SIGTERM/SIGINT.

The separate scheduled PostgreSQL planner runs every five minutes when its opt-in
variable and database secret are present. It validates and persists goal plans and
queues ready tasks; it does **not** start this worker process. This is intentional:
real model-task execution requires a task-scoped provider approval and exact model
allowlist. Paid providers additionally require the shared budget ledger plus trusted
quote and settlement resolvers. The PostgreSQL approval backend currently supports
free-only OpenRouter tasks. The mock provider remains disabled for shared production
queues.


For multiple worker hosts, set `GEOLINK_USAGE_BACKEND=postgresql` and point
`GEOLINK_USAGE_DATABASE_URL` at the shared PostgreSQL control-plane database
(or reuse `GEOLINK_DATABASE_URL`). The default remains local SQLite. The shared
ledger stores token/latency metadata only; monetary cost remains unknown unless
a trusted pricing source is integrated.
