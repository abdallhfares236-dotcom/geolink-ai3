# Worker leases and fencing

## Claim protocol

Each successful `SQLiteTaskQueue.claim_next` creates a fresh, unguessable
`lease_token`. The token is a fencing capability for that exact claim attempt.

- `heartbeat`, `complete`, and `fail` require the claim's token.
- A reclaimed job receives a new token, even when the same runtime worker ID
  claims it again.
- A stale token cannot renew, complete, or fail the newer attempt.
- The token is returned only by `claim_next`; public `get` and `list_jobs`
  views omit it.

Existing SQLite databases are migrated in place by adding the nullable token
column. Existing in-flight claims without a token cannot complete under the
new protocol; they must expire and be reclaimed by an upgraded worker.

## Cooperative cancellation

The dispatcher renews leases in a heartbeat thread. If renewal fails, it sets
`WorkerContext.lease_lost`. Trusted handlers should:

1. Call `context.ensure_lease()` before irreversible operations.
2. Check `context.lease_lost.is_set()` between long-running steps.
3. Use idempotency keys for external side effects.
4. Avoid committing external effects after lease loss.

The dispatcher will not mark a result complete or failed after it detects lease
loss. Python cannot safely force-kill an arbitrary synchronous handler, so
handlers must cooperate. Fencing protects queue state; it does not roll back an
external API call already performed by a non-cooperative handler.

## Deployment boundary

This implementation is a single-host SQLite coordination primitive. WAL and
fencing protect concurrent workers sharing the same local database file, but
SQLite on a local disk is not a multi-host distributed queue. Before running
workers across multiple hosts, replace the queue backend with a shared
transactional service such as PostgreSQL and preserve the same fencing-token
contract.
