# PostgreSQL approval schema rollout

The approval runtime factory deliberately does not create production tables. Apply
`migrations/20261223_postgres_tool_approvals.sql` once to the shared database
before enabling PostgreSQL-backed approval requests.

## Required repository configuration

- Add the shared PostgreSQL connection URL as the GitHub Actions secret
  `GEOLINK_DATABASE_URL`.
- Add the authorized GitHub usernames as a comma-separated Actions variable
  `GEOLINK_SCHEMA_MIGRATOR_ALLOWLIST`.
- Keep the database URL out of Actions variables, source files, workflow inputs,
  and logs.

## Phone-friendly execution

1. Open the repository's Actions tab.
2. Select **GeoLink PostgreSQL Approval Schema Migration**.
3. Choose **Run workflow** on the `main` branch.
4. Change `confirm_apply` to `YES` only when the shared database and backup are ready.
5. Start the workflow and inspect its result. The job also requires the dispatching
   account to appear in the protected allowlist.

The workflow is manual-only, serialized, restricted to `main`, and rejects
reruns and unapproved actors. It applies only the tool-approval table migration;
it does not migrate existing SQLite records, enable the worker, or switch the
application to PostgreSQL.

After a successful migration, runtime cutover is a separate operation requiring
`GEOLINK_APPROVAL_BACKEND=postgresql` and a controlled worker deployment.
