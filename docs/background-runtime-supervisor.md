# GeoLink Background Runtime Supervisor

## Purpose

`background_runtime.py` composes the existing durable worker loop and continuous
planning loop into one supervised process. It starts both loops concurrently,
requests graceful shutdown of both, records secret-free component status, and
stops the peer component if either loop exits unexpectedly or raises an exception.

It does not replace `WorkerService`, `ContinuousPlanningEngine`, or
`PlanningService`; it coordinates their lifecycle.

## Process model

- One planner/control-plane process owns the SQLite planning metadata database.
  Do not start multiple planner supervisors against the same SQLite metadata store.
- Worker processes may be replicated across hosts when `GEOLINK_QUEUE_BACKEND=postgresql`
  and all workers use the same PostgreSQL queue.
- SQLite queue mode is for local single-host development only.
- PostgreSQL queue leases, fencing tokens, and idempotency protect task claiming;
  task handlers must still be idempotent for external side effects.
- The supervisor exposes an in-memory `health_snapshot()`. It is not a network
  health endpoint or persistent telemetry store.

## Start in an application entrypoint

Construct the trusted worker registry/team manager, planning engine, and planning
service in the deployment's application factory, then pass the resulting services
to `BackgroundRuntime(worker_service, planning_service)` and call
`run_forever()`. Keep model planning callbacks, team registrations, provider
allowlists, budget ledgers, and approval resolvers in trusted application code;
never deserialize executable callbacks or credentials from a goal payload.

Call `request_stop()` on SIGTERM/SIGINT from the process entrypoint. The supervisor
then asks both loops to stop gracefully and closes worker resources after its
thread exits. If a handler exceeds the configured join timeout, the snapshot reports
`shutdown_timed_out`; Python cannot safely kill that handler thread.

## Continuous operation and recovery

This module provides an always-on process loop, not a hosted server by itself.
Deploy it under a process manager (systemd, Docker restart policy, or Kubernetes)
with automatic restart on failure, persistent PostgreSQL storage, health checks,
resource limits, and log collection. On restart, queued jobs are reclaimed after
their database-backed leases expire; planning resumes from its persisted goal and
revision records.

The planning metadata database currently remains SQLite and therefore requires a
single planner process on durable storage. Migrating planning metadata/events to
PostgreSQL is a separate prerequisite for active-active planner replicas.

## Safety defaults

- The worker's default provider remains mock; paid providers still require explicit
  task approval, provider allowlisting, and budget/quote/settlement dependencies.
- The supervisor never enables paid calls or changes worker permissions.
- Error reporting includes exception types only, not exception messages or secrets.
- Long-running tasks must have bounded step timeouts, heartbeat/lease renewal,
  retry limits, and idempotent handlers.
- Human approval remains required for deployments, destructive operations, and
  external actions with material impact.
