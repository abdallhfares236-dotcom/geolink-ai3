# GeoLink Persistent Task Queue

## Purpose

`SQLiteTaskQueue` is a file-backed, standard-library queue for durable task records. It is intended as a local foundation for external worker processes, not as a complete cloud orchestration service. `GeoLinkOrchestrator` can use it through optional `task_queue=` injection and exposes `enqueue_background_task()` and `claim_background_task()`; it does not execute claimed work.

## Lifecycle

A task moves through:

`queued → running → completed`

A worker claims a queued task and receives a time-limited lease. The worker must complete, fail, or periodically heartbeat the lease. If a worker disappears, another worker can reclaim the task after lease expiry. Failed tasks return to the queue while attempts remain; after the configured attempt limit they become failed. A worker may also explicitly mark a permanent validation or configuration error as non-retryable; such a job becomes failed immediately without consuming the remaining retry budget.

## Guarantees and boundaries

- SQLite transactions with `BEGIN IMMEDIATE` serialize claims so two workers do not claim the same ready task concurrently.
- An optional unique idempotency key prevents duplicate enqueueing in the same database.
- Worker ownership and lease expiry are checked before heartbeat, completion, and failure.
- Task payloads are JSON objects with a configurable size limit.
- The default database path is `data/geolink_jobs.sqlite3`; database files are ignored by Git.
- The queue is file-backed by design. Use a persistent volume for deployments; an ephemeral cloud filesystem will lose queued work when replaced.
- This is a single-host SQLite design, not a multi-region/distributed queue. Do not place the database on an unreliable network filesystem.
- Queue payloads and results are stored as ordinary JSON on disk. Never store API keys, passwords, access tokens, or other secrets in them.
- The queue does not execute tasks, provide a sandbox, or guarantee exactly-once external side effects. Workers must make external operations idempotent and reconcile outcomes after crashes.
- `WorkerDispatcher` renews leases automatically while its trusted handler is active. Direct users of `SQLiteTaskQueue.claim_next()` remain responsible for calling `heartbeat()` themselves.

## Minimal use

```python
from task_queue import SQLiteTaskQueue

queue = SQLiteTaskQueue("data/geolink_jobs.sqlite3")
created = queue.enqueue(
    "research",
    {"goal": "Compare agent orchestration patterns"},
    idempotency_key="research:agent-patterns:v1",
)
job = queue.claim_next("worker-1", lease_seconds=90)

if job is not None:
    # Dispatch to a reviewed worker implementation here.
    queue.complete(job["id"], "worker-1", {"summary": "..."})
```

## Verification

`test_task_queue.py` covers persistence across queue instances, duplicate enqueue protection, lease ownership, completion, retry limits, stale-worker rejection, lease reclamation, and payload validation. GitHub Actions is the authoritative result for branch tests.
