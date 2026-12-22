# PostgreSQL worker presence

GeoLink can publish durable process-level worker presence to the shared PostgreSQL
control plane. Each worker process receives a unique UUID instance ID and writes an
online heartbeat with worker ID, host, role, provider, task types, and capabilities.
The database server supplies the heartbeat timestamp and lease expiry.

## Explicit setup

1. Apply `migrations/20261222_worker_presence.sql` with an authorized schema-owner
   during a controlled maintenance window.
2. Configure the worker with the same shared PostgreSQL queue URL and set
   `GEOLINK_WORKER_PRESENCE_ENABLED=true`.
3. Optionally set `GEOLINK_WORKER_HEARTBEAT_INTERVAL_SECONDS=30` and
   `GEOLINK_WORKER_PRESENCE_LEASE_SECONDS=90`. The interval must be less than half
   the lease; leases are bounded to 15-300 seconds.
4. Start the worker service. It writes an initial heartbeat synchronously before
   claiming tasks, then renews the lease from a separate heartbeat thread while
   idle or processing. Graceful shutdown marks the instance offline.

## Failure and recovery

- Presence is opt-in and has no effect on SQLite workers or deployments that do not
  enable it.
- When enabled, a missing migration or failed initial heartbeat prevents the worker
  from starting its task loop.
- A later heartbeat failure requests worker shutdown; the current dispatch may finish,
  but no new tasks are claimed.
- A process crash cannot mark itself offline; its server-timed lease expires and
  telemetry must classify it as stale.
- Runtime code never creates or alters the presence table. Apply the migration
  explicitly before enabling this feature.
- Presence reports process metadata only; it does not store task payloads, prompts,
  credentials, model responses, or customer content.
