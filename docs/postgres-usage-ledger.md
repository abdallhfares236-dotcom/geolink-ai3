# PostgreSQL usage ledger

GeoLink can store normalized model-usage metadata in the same shared PostgreSQL database used by the queue, budget ledger, approvals, audit events, and institutional continuity store.

## Configuration

- `GEOLINK_USAGE_BACKEND=auto`: use PostgreSQL when `GEOLINK_DATABASE_URL` is PostgreSQL; otherwise use durable SQLite.
- `GEOLINK_USAGE_BACKEND=postgresql`: require `GEOLINK_DATABASE_URL`.
- `GEOLINK_USAGE_BACKEND=sqlite`: use `GEOLINK_USAGE_DB_PATH`.

The ledger is idempotent by event ID and append-only. It stores provider/model identifiers, task ID, token counts, latency, mock/live flag, and timestamp. It does not store prompts or raw provider payloads. Estimated cost remains null; only the verified pricing catalog and budget ledger may authorize and account for paid calls.

PostgreSQL enforces append-only behavior with a database trigger. No paid inference is initiated by enabling the usage ledger.
