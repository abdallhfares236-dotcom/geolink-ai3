# Runtime approval backend selection

GeoLink runtimes can share the durable approval table across cloud processes by
setting:

- `GEOLINK_APPROVAL_BACKEND=postgresql`
- `GEOLINK_DATABASE_URL` to the shared PostgreSQL connection URL.

The PostgreSQL approval table must first be provisioned by
`migrations/20261223_postgres_tool_approvals.sql` using an authorized schema
owner. Runtime constructors do not run DDL and do not silently fall back to
SQLite if PostgreSQL is selected but unavailable.

For local development, SQLite remains the default. Its path can be overridden
with `GEOLINK_APPROVAL_SQLITE_PATH`; callers such as SkillRegistry may provide
a registry-relative path.

The factory returns the existing `AuthenticatedApprovalService` facade. A
runtime without a trusted principal provider can create and consume approvals
but cannot make administrative decisions; decisions remain fail-closed.
