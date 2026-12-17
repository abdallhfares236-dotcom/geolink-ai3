# GeoLink Background Worker Service

## What this adds

`worker_service.py` provides a long-running process that repeatedly polls the durable
SQLite queue, dispatches registered trusted handlers, sleeps when the queue is empty,
backs off after infrastructure errors, and stops cleanly on SIGTERM/SIGINT.

The default executable is:

```bash
python -m worker_service
```

The default configuration uses the `mock` provider. It does not make paid API calls,
install infrastructure, or start itself in the cloud. A real background worker exists
only while this process is running on an available host.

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

The queue database path must be the same for the web process and worker. SQLite is a
single-host coordination mechanism; run the app and worker against the same persistent
local volume on one host. Do not share this SQLite database across multiple hosts or
unreliable network filesystems.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `GEOLINK_DB_PATH` | `data/geolink_jobs.sqlite3` | Persistent task queue |
| `GEOLINK_USAGE_DB_PATH` | `data/geolink_usage.sqlite3` | Usage ledger |
| `GEOLINK_WORKER_ID` | `geolink-model-worker` | Stable runtime worker identity |
| `GEOLINK_WORKER_PROVIDER` | `mock` | Model provider selected by the trusted worker |
| `GEOLINK_WORKER_CONCURRENCY` | `1` | Number of concurrent worker loops in this process (1-32) |
| `GEOLINK_ALLOW_PAID_CALLS` | unset | Must be explicitly set to `true`/ `1` to permit paid providers |

Never put API keys in task payloads. Provider credentials belong in the host's secret
manager/environment. The adapter still rejects budgeted tasks because hard spend
enforcement is not implemented. Do not set paid-call authorization until a verified
budget and monitoring policy is in place.

## Operational limits

- The default process runs one worker loop. Set `GEOLINK_WORKER_CONCURRENCY` to
  2-32 to run a bounded thread-based worker fleet over the same local SQLite queue.
  Each loop has a distinct runtime identity and obtains its own fenced lease.
- The fleet concurrency cap is local to one process. Multiple processes can share
  a same-host local SQLite database, but SQLite remains single-host only; use a
  shared transactional queue backend before scaling across hosts.
- The dispatcher renews the current job lease while a handler is active. If the process
  dies, the lease expires and the task can be retried.
- Retries are at-least-once, not exactly-once. Handlers that perform external side
  effects must use idempotency keys and reconcile uncertain outcomes.
- A running model HTTP request cannot yet be forcibly cancelled at its task deadline.
- The service does not create cloud compute, persistent disks, credentials, or network
  access. The operator must deploy it as an always-on worker process on a host that
  remains available.
- This worker runs only the registered model-task handler. It does not execute arbitrary
  generated code, commit to GitHub, or bypass tool approvals.

## Verification

`test_worker_service.py` exercises continuous polling, bounded test runs, graceful
stop requests, safe error reporting, and a complete mock-mode model task through the
real queue/dispatcher path.
