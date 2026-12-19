# PostgreSQL tool-audit operations

GeoLink uses a shared PostgreSQL event store when `GEOLINK_DATABASE_URL` points to PostgreSQL and `GEOLINK_AUDIT_BACKEND` is `auto` or `postgresql`. For a single-process local run, the default remains a durable SQLite file.

## Guarantees

- Each event is inserted in its own transaction and receives a unique UUID.
- Event details are bounded and redacted by sensitive key names before persistence.
- Reads are bounded to at most 500 newest events.
- PostgreSQL installs a database trigger that rejects UPDATE and DELETE, not merely an application-level convention.
- Independent workers can append concurrently; the integration test exercises concurrent writers against the CI PostgreSQL service.

## Limits

- The store is append-only for the application database role, but a database owner/superuser can still disable triggers or alter schema. Use a dedicated least-privilege runtime role in production.
- Audit metadata is not a substitute for a separate immutable offsite backup or security event archive.
- Avoid putting raw tool arguments, credentials, or personal data into audit details. The redactor is defense in depth, not a universal secret detector.

## Validation

The baseline CI runs the complete suite. The parallel cloud-workstream workflow independently assigns the governance/audit suite to its own PostgreSQL-backed runner, alongside model-routing, planning/worker, and budget/memory workstreams.

The governance/audit cloud workstream publishes a unique JUnit artifact. The workflow aggregator checks that all four domain workstreams returned a report and fails the overall run if any workstream reports test failures or errors.
The parallel matrix includes both repository-root test modules and the nested `tests/` integration suite, so the specialized workstreams cover the same test inventory as the full baseline rather than only top-level files.
The repository also runs the same domain-specific test files on branch pushes, not only pull-request events, so an exact branch head can be validated independently while the PR is being rebased or reviewed.
