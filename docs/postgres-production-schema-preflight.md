# PostgreSQL production schema preflight

Run **GeoLink PostgreSQL Production Schema Preflight** from GitHub Actions
(`workflow_dispatch`) before enabling a PostgreSQL-backed component.

The workflow reads `GEOLINK_DATABASE_URL` from the repository secret and
checks only the current schema's table names. It does not print the URL, read
table rows, apply migrations, or modify the database.

The enabled feature variables determine the additional schemas checked:

- Planner: durable goals, plans, jobs, and scheduler leases.
- Free-model worker: `geolink_worker_presence`.
- Executive supervisor: executive cycles and workforce lifecycle tables.
- PostgreSQL provider approvals: task-scoped provider approval table.
- Portable skill context: shared portable skill catalog.

A degraded report lists missing table names and the corresponding reviewed
operator migration where applicable. Apply SQL only after confirming the target
Prisma Postgres project, checking backup/restore readiness, and using a schema
owner/migration role. Never paste database URLs or credentials into workflow
logs or issues.

This preflight is diagnostic only; a ready result is not proof that a worker
has executed a task or that the service is continuously available.
