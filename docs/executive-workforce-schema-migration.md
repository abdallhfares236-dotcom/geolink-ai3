# Executive and workforce schema migration

The executive supervisor and durable workforce evaluation ledger use operator-managed PostgreSQL schema. Runtime services are read-only with respect to DDL; they must not create missing tables on startup.

The guarded workflow `.github/workflows/executive-workforce-schema-migration.yml` applies exactly these reviewed, idempotent migrations:

- `migrations/20261223_executive_management.sql`
- `migrations/20270101_agent_evaluation_evidence.sql`

The workflow is manual-only and requires all of the following:

1. The run is started from `main`.
2. The operator explicitly selects `YES` for `confirm_apply` (the default is `NO`).
3. The authenticated GitHub actor appears in the comma-separated `GEOLINK_SCHEMA_MIGRATOR_ALLOWLIST` repository variable.
4. A PostgreSQL connection is available through `GEOLINK_SCHEMA_OWNER_DATABASE_URL` (preferred) or `GEOLINK_DATABASE_URL`, and the connected role is verified as the current schema owner or a superuser before any DDL.

After applying the migrations, the workflow verifies all six tables and both append-only evaluation triggers. It then grants the runtime database role only the required schema/table privileges (SELECT/INSERT, plus UPDATE on lifecycle heads), verifies those privileges through the runtime connection, runs the normal read-only schema preflight, and executes one bounded executive supervision cycle with dispatch explicitly disabled. It never grants DELETE, TRUNCATE, or DDL privileges. It does not grant provider approvals, claim tasks, start workers, or call model providers.

If the role check fails, no migration is attempted. If either migration or verification fails, the workflow stops and the supervisor does not run. Re-running is safe because the reviewed migrations use idempotent table/index/trigger setup.

A successful workflow proves the migration and one bounded supervisor cycle only. It does not prove worker execution, continuous uptime, or 24/7 operation.


The final acceptance step reconnects through the runtime role and reads back the exact `schema-migration-<run_id>-<attempt>` cycle. It fails if the cycle row is absent or its JSON record is empty, and it also asserts that no dispatch receipt exists for that cycle. The report contains only bounded metadata and is explicitly read-only. This closes the gap between a successful supervisor process exit and proof that its decision record was durably committed; it still does not prove that proposals were approved, workers dispatched, or tasks executed.
