# PostgreSQL usage ledger

GeoLink can persist normalized model usage metadata to the same shared PostgreSQL database used by its queue, budget, approval, and audit stores.

Configuration:
- `GEOLINK_USAGE_BACKEND=auto` selects PostgreSQL when `GEOLINK_DATABASE_URL` is PostgreSQL; otherwise durable SQLite.
- `GEOLINK_USAGE_BACKEND=postgresql` requires `GEOLINK_DATABASE_URL`.
- `GEOLINK_USAGE_BACKEND=sqlite` uses `GEOLINK_USAGE_DB_PATH`.

The contract is idempotent by event ID and stores only provider/model identifiers, token counts, latency, mock/live flag, and timestamp. Prompts and provider payloads are never persisted. Estimated cost remains NULL; only the verified price quote and budget ledger may authorize and account for paid calls. PostgreSQL rejects UPDATE and DELETE through a database trigger.
