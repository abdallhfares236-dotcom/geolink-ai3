# Shared PostgreSQL Control Plane — Phase 4 Architecture

## Purpose

The PostgreSQL task queue and budget ledger make worker execution shareable across hosts, but they do not yet make the whole institution multi-host safe. The continuous-planning metadata, external-handoff lifecycle journal, model-usage ledger, and parts of institutional memory still use local SQLite files.

This document defines the next migration boundary. It is an implementation contract and rollout plan, **not a claim that the migration or a production deployment has already happened**.

## Target topology

- **PostgreSQL is the authoritative shared control-plane store** for goals, plan revisions, plan-to-job mappings, handoff lifecycle records, usage events, and scheduler ownership.
- **The PostgreSQL task queue remains the execution source of truth** for worker job state. A plan step is complete only when its referenced queue job is verified as completed.
- **Workers remain stateless between leases**. They may run on multiple hosts and must use the same PostgreSQL database and the same trusted worker registry/configuration.
- **SQLite remains a supported local/development backend**, not a shared multi-host coordination mechanism.
- **Model providers remain behind the existing provider registry, per-task approval, and budget gate**. Storage migration must not broaden provider permissions or enable paid calls.

## Shared schema boundaries

Use a versioned SQLAlchemy migration set (Alembic or an equally explicit migration runner) with a single schema-version table. Apply migrations under a PostgreSQL advisory lock so two application instances cannot race schema changes.

### 1. Planning state

Recommended tables:

- `geolink_goals`: goal ID, objective, team ID, active revision, created/updated timestamps, optimistic version.
- `geolink_plan_revisions`: goal ID + revision primary key, unique run ID, canonical plan JSONB, status, creation time.
- `geolink_plan_jobs`: goal/revision/step primary key, unique queue job ID, creation time.
- `geolink_plan_completed`: goal/revision/step primary key and the source revision that verified completion.
- `geolink_plan_events`: append-only event ID, goal/revision, event type, bounded safe detail JSONB, database timestamp.

All revision changes must compare the expected active revision in the same transaction. Completed steps may be inherited only after the queue backend confirms completion; their worker, task type, payload, and dependency definition must remain byte-for-byte/canonically equivalent across replans. Enforce bounded DAG size and payload size before persistence.

### 2. External handoff lifecycle

- `external_handoffs`: correlation ID primary key, unique idempotency key, actor/task/project references, request digest, state, timestamps, optimistic version.
- `external_handoff_events`: append-only event ID, correlation ID, authenticated actor reference, previous/next state, allowlisted detail JSONB, database timestamp.

Keep prompts, objectives, credentials, provider request/response bodies, and artifact bytes out of the lifecycle journal. Authenticate and authorize before the first durable transition. Enforce state transition and compare-and-swap rules in one database transaction. A replay with the same idempotency key and digest returns the original record; a different digest is a conflict.

### 3. Model usage

- `geolink_usage_events`: unique event ID, task ID, provider/model identifiers, measured input/output/total tokens, latency, mock/live classification, optional verified cost reference, database timestamp.

Usage events are append-only and idempotent. Do not infer cost from token counts. A monetary value is permitted only when supplied by a trusted, versioned pricing/settlement source and linked to its provenance reference. Do not persist prompts, completions, API keys, or raw provider payloads.

### 4. Scheduler ownership and outbox

- `geolink_scheduler_leases`: scheduler name, owner ID, fencing generation, lease expiry, heartbeat timestamp.
- `geolink_outbox`: event ID, aggregate ID, event type, bounded payload, created/delivered timestamps, attempt count, next attempt time.

A planner process must acquire/renew a database-backed fenced lease before advancing goals. A stale planner must be unable to commit a plan revision after losing ownership. Use a transactional outbox for cross-boundary notifications and queue submissions where a local transaction cannot atomically cover both stores. Consumers must be idempotent. This provides at-least-once delivery with deduplication, **not exactly-once external side effects**.

## Transaction and concurrency rules

1. Use database transactions for every state transition and append its audit event in the same transaction.
2. Use unique constraints for idempotency keys and event IDs; compare canonical request digests on replay.
3. Use optimistic version/CAS checks for goals and handoffs. Do not silently overwrite a concurrent writer.
4. Acquire multiple budget/account locks in deterministic sorted order, preserving the existing budget-ledger discipline.
5. Use database time for leases and fencing generations for ownership; do not depend on host wall-clock agreement.
6. Bound JSON payloads, event details, query limits, retries, and lease durations.
7. Redact exception details before they enter audit records. Never log secrets or raw provider content.
8. Keep queue job status authoritative for execution completion; planner events are an audit trail, not proof that a worker completed a task.

## SQLite-to-PostgreSQL migration protocol

Do not use uncontrolled dual writes. A migration must be restartable and preserve the source.

1. **Preflight:** record source database paths, schema versions, row counts, primary-key ranges, and a canonical SHA-256 digest per table. Check foreign-key integrity and reject malformed rows.
2. **Quiesce writers:** stop the planning scheduler and handoff intake; allow active worker leases to finish or expire under an explicit maintenance policy. Keep the source databases unchanged.
3. **Snapshot:** create SQLite online backups (not raw copies of live WAL databases). Record backup checksums and timestamps.
4. **Import:** load into PostgreSQL in dependency order within a migration transaction. Use stable IDs and conflict-as-error semantics; never overwrite a non-identical destination row.
5. **Verify:** compare row counts, unique IDs, canonical per-row/table digests, foreign-key relationships, event ordering, and active goal/revision pointers. Verify queue job references against the shared queue.
6. **Cut over:** switch one control-plane instance to PostgreSQL using deployment configuration, perform read/write smoke tests, then enable the scheduler lease. Re-enable handoff intake only after the idempotency and authorization checks pass.
7. **Retain recovery point:** preserve read-only SQLite backups with checksums and documented retention. Do not delete or mutate the original databases as part of cutover.
8. **Rollback:** stop new writes, preserve the PostgreSQL snapshot and audit logs, then restore the last verified SQLite snapshot only if no post-cutover writes would be lost. If writes occurred, reconcile them explicitly; never silently discard them.

The importer must expose a dry-run report and a machine-readable manifest. It must be safe to rerun: identical rows are accepted as already imported, conflicting rows stop the migration and produce a redacted conflict report.

## Configuration and rollout

Suggested deployment configuration:

- `GEOLINK_STATE_BACKEND=sqlite|postgresql`
- `GEOLINK_DATABASE_URL` — trusted secret/config injection; never accepted from task payloads.
- `GEOLINK_PLANNER_LEASE_SECONDS` — bounded deployment setting.
- `GEOLINK_MIGRATION_MODE=dry_run|apply` — explicit operator-controlled migration mode.

Rollout order:

1. Introduce storage protocols and PostgreSQL implementations while preserving the SQLite contract.
2. Add PostgreSQL integration tests for concurrent CAS, duplicate/replay races, rollback behavior, event atomicity, and connection interruption.
3. Add the verified SQLite snapshot/import tool and migration manifest.
4. Wire WorkerService and ContinuousPlanningEngine to the same shared control-plane backend.
5. Add fenced scheduler ownership and transactional outbox processing.
6. Run CI against ephemeral PostgreSQL and SQLite; require both suites to pass on the exact commit.
7. Deploy only after a real PostgreSQL instance, backups, TLS/network policy, credentials, monitoring, and restore drills are configured.

## Acceptance criteria

- Two independent application processes can safely read/write the same goals and handoffs without lost updates or duplicate records.
- Concurrent duplicate handoff submissions converge on one record; conflicting idempotency reuse is rejected.
- Concurrent replans cannot both publish the same next revision.
- A stale scheduler lease cannot commit after a newer fencing generation is issued.
- Plan-step completion always derives from the shared queue record.
- Usage events are append-only, idempotent, and do not invent provider costs.
- SQLite migration is repeatable, verifiable, non-destructive, and produces a recoverable manifest.
- Both SQLite and PostgreSQL integration suites pass on the exact PR head.
- No paid provider calls or production writes are needed for CI.

## Current implementation boundary

At the time this design is introduced, the repository already contains a PostgreSQL task queue and PostgreSQL budget ledger, plus SQLite-backed continuous-planning metadata, external-handoff lifecycle, usage ledger, and memory components. The above shared control-plane migration is therefore the next required integration phase. This document does not claim that these remaining stores have already been migrated, that a production database exists, or that GeoLink is deployed as a multi-host institution.
