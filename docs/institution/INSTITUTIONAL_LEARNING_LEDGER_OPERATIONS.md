# Institutional learning ledger operations

## Purpose

The free-first capability cycle writes an evidence report to the institutional
PostgreSQL learning ledger only when the production table already exists.
Runtime workflows intentionally do not run production DDL. GitHub Actions
artifact retention is a temporary evidence copy, not a substitute for the
durable ledger.

## Apply the approved migration

Migration file:

`migrations/20261228_institutional_learning_ledger.sql`

Apply it once using an authorized PostgreSQL schema-owner account through the
database provider's SQL console or an approved `psql` session. Do not paste a
database URL, password, or other secret into GitHub issues, pull requests, logs,
or chat.

Example with a securely configured local `psql` session:

```sh
psql "$GEOLINK_DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f migrations/20261228_institutional_learning_ledger.sql
```

The migration is transactional and uses `CREATE TABLE IF NOT EXISTS` and
`CREATE INDEX IF NOT EXISTS`, so an authorized operator can safely verify and
apply it without the application attempting schema changes. Confirm that the
target URL is the intended production database before execution.

## Verify schema presence

Run this read-only query in the same database configured for
`GEOLINK_DATABASE_URL`:

```sql
SELECT
  to_regclass('geolink_institutional_learning_cycles') AS ledger_table;
```

A non-NULL result confirms the table is visible in the current search path.
Then verify its expected columns:

```sql
SELECT column_name, data_type
FROM information_schema.columns
WHERE table_name = 'geolink_institutional_learning_cycles'
ORDER BY ordinal_position;
```

Expected columns are `cycle_id`, `content_hash`, `report_json`, and
`created_at`.

## Verify an actual learning-cycle write

After the table exists, rerun the
`GeoLink Free-First Capability Acquisition Cycle` workflow on `main` (or
wait for its next scheduled run). Inspect the JSON report for:

- `learning.persistence = "postgresql_learning_ledger"`
- `learning.stored = true`
- a non-empty `learning.cycle_id` and `learning.content_hash`

Then query the exact cycle:

```sql
SELECT cycle_id, content_hash, created_at
FROM geolink_institutional_learning_cycles
WHERE cycle_id = '<cycle_id from the report>';
```

The row's `cycle_id` and `content_hash` must match the report. A successful
artifact upload alone is not proof of a PostgreSQL write. If the workflow says
`not_configured`, `schema_missing_migration_not_applied`, or
`stored: false`, durable learning persistence remains unverified.

## Safety and recovery

- Keep `GEOLINK_DATABASE_URL` in GitHub Actions secrets; never expose it.
- Do not grant schema-owner privileges to routine worker identities.
- Do not let runtime workers or skills execute DDL.
- The ledger is append-only through its application API. Replaying the same
  cycle ID and content is idempotent; reusing an ID with different content must
  fail closed.
- Retain the CI artifact while diagnosing failures, but label it as temporary
  evidence rather than durable institutional memory.
