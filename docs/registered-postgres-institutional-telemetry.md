# Registered PostgreSQL institutional telemetry collector

## Purpose

`institutional_telemetry_collector.py` collects aggregate operational signals through the existing registered database connector. It accepts only an opaque connection ID and calls the connector's read-only schema inspection and bounded query functions.

It does **not** read a database URL, initialize or migrate tables, claim tasks, update expired approvals, inspect task payloads, or return task identifiers, model names, secrets, or credentials.

## Configuration

1. Configure a least-privilege PostgreSQL role that can only connect and SELECT from the required GeoLink tables.
2. Register that connection through the existing server-owned `GEOLINK_DATABASE_CONNECTIONS_JSON` mapping and its environment-variable-backed URL. Preserve the connector's exact hostname allowlist, TLS verification, DNS pinning, and private-network policy.
3. Set `GEOLINK_AUDIT_DATABASE_CONNECTION_ID` to the opaque registered ID. Do not put a URL or credential in this variable.

The collector rejects unregistered IDs, SQLite connections, invalid aggregate results, and failed queries.

## Run

```bash
python institutional_telemetry_collector.py --output /tmp/geolink-telemetry.json
python institutional_audit_runner.py /tmp/geolink-telemetry.json --output /tmp/geolink-audit.json
```

Or pass the opaque ID explicitly with `--connection-id`. The output contains aggregate counters only.

## Signals currently observed

- PostgreSQL queue: failed jobs and expired running leases.
- Provider approvals: approvals still marked approved whose expiry timestamp has passed.
- Budget ledger: exhausted budget accounts and reservations settled above their quoted reservation.

## Deliberate telemetry gaps

The collector explicitly leaves these signals unavailable until a trustworthy source is implemented:

- Worker presence leases and fencing-rejection events (no durable worker-presence telemetry table is currently exposed).
- Stale-owner write attempts, revoked approval route demotions, and unapproved worker claims (the current schema does not expose a complete independently queryable event contract for these counts).
- Unknown-cost tasks (usage events currently live in a separate SQLite ledger and are not joined to PostgreSQL task identities).
- GitHub Actions workflow failures (requires a separately authenticated, read-only GitHub Actions collector).

These fields are left null or their section is marked unobserved. The audit classifier must report them as gaps; it must never substitute zero.

## Security and limits

- Read-only database access only; no SQL writes, DDL, migrations, task claims, repair, or production mutation.
- The database connector enforces registered connection IDs, exact hostname allowlists, TLS verification, DNS/IP policy, read-only transactions, statement timeouts, SELECT-only queries, and row caps.
- Queries return one aggregate row each. No task IDs, payloads, model names, or user content are collected.
- A successful collection proves only that the listed database counters were readable at collection time. It does not prove worker liveness, workflow health, or continuous institutional operation.

## Worker presence extension

When the explicit worker-presence migration is installed, the collector checks
`geolink_worker_presence` for aggregate expired-lease counts. It does not
read worker identifiers or metadata. Fencing-rejection counts remain explicitly
unknown because the worker runtime does not persist those events yet.
