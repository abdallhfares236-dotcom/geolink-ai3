# ADR: Unified PostgreSQL Scheduler Lease Contract

- Status: Proposed
- Scope: PR #27 (`feature/postgres-fenced-planner-leases`), PR #43 (institutional PostgreSQL state), PR #45 (PlanningStore protocol), PR #48 (opt-in PostgreSQL planner), and the original planning feature in PR #22
- Date: 2026-12-18
- Safety: This ADR records the current source-level contract and integration decision. It does not authorize merging or production database migration.

## Verified current state

The earlier draft of this ADR described two incompatible table schemas. That description is stale.

At the inspected PR heads:

- PR #43, `postgres_institutional_state.py`, creates `geolink_scheduler_leases` with the canonical columns below.
- PR #27, `postgres_scheduler_lease.py`, creates the same table with the same column names and nullability.
- PR #27's `lease_until` and `heartbeat_at` are compatibility keys in the returned Python dictionary; they are not database columns.
- Both implementations use database-clock expiry, strict finite 1–300 second durations, and advance the fencing generation after an expired lease, including reacquisition by the same owner.
- PR #27 exposes `acquire_scheduler_lease(...)`, `renew_scheduler_lease(...)`, and `release_scheduler_lease(...)` compatibility wrappers in addition to its original short names.
- PR #43 validates scheduler owner and fencing generation in the same transaction as protected plan revision, plan-job mapping, and status writes.
- PR #45 formalizes the `PlanningStore` contract, including mappings and inherited completions.
- PR #48 adds an opt-in `PostgreSQLContinuousPlanningEngine` that uses the contract and fenced PostgreSQL store. The original `ContinuousPlanningEngine` remains SQLite-backed and the local SQLite path remains the default.
- Queue enqueue and planner metadata remain separate transactions. Stable team/run/step idempotency keys make retries converge on the same queue job, but this is not a distributed exactly-once guarantee. The PostgreSQL outbox exists but is not yet the planner dispatch transport.

Canonical table shape currently implemented by both PR #43 and PR #27:

```sql
CREATE TABLE geolink_scheduler_leases (
    scheduler_name VARCHAR(120) PRIMARY KEY,
    owner_id VARCHAR(120) NOT NULL,
    fencing_generation BIGINT NOT NULL,
    lease_expires_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK (fencing_generation > 0)
);
```

## Remaining contract drift

The schema collision is no longer present at the inspected heads. Public naming and duration policy are aligned, but the underlying acquire/renew/release algorithms remain duplicated.

| Concern | PR #43 institutional store | PR #27 scheduler lease store |
|---|---|---|
| Canonical acquire API | `acquire_scheduler_lease(...)` | compatibility wrapper plus `acquire(...)` |
| Canonical renew API | `renew_scheduler_lease(...)` | compatibility wrapper plus `renew(...)` |
| Canonical release API | `release_scheduler_lease(...)` | compatibility wrapper plus `release(...)` |
| Current-owner check | enforced in protected writes in the same transaction | explicit `is_current(...)` plus owner/generation conditions for renew/release |
| Lease duration | strict finite 1–300 seconds | strict finite 1–300 seconds |
| Return shape | canonical store result | canonical keys plus legacy `lease_until` / `heartbeat_at` aliases |

The duplicate algorithms can drift even though the schema and method names match. A standalone `is_current` check remains informational and must never authorize a later write; protected state changes must repeat owner/generation validation inside the write transaction.

## Decision

1. PR #43 remains the owner of institutional goal/revision/event/outbox persistence and the fencing checks protecting its writes.
2. The scheduler lease behavior must have one implementation and one documented contract. PR #27 should become a thin compatibility facade or be refactored to reuse a shared implementation; it must not maintain a second independently evolving lease algorithm.
3. Preserve existing method names as compatibility wrappers during migration, but make them delegate to the canonical implementation.
4. Standardize lease duration validation to a strict finite range of 1–300 seconds. Reject invalid values; do not silently clamp.
5. Keep fencing generations positive and monotonically increasing after every expiry/takeover. Renewal and release must match scheduler, owner, and generation. Renewal must not revive an expired lease.
6. Every protected state mutation must validate the current owner and generation in the same database transaction as the mutation.
7. Do not introduce a schema migration solely to reconcile the current PR #43/#27 heads: their inspected column layouts already match. If a deployed database is later found with the historical `lease_until`/`heartbeat_at` schema, add a separately reviewed, introspective, transactional migration that preserves the maximum generation and refuses ambiguous data. No deployed database with that historical schema has been established by this source review.
8. PR #45 and PR #48 provide the formal store protocol and an opt-in PostgreSQL planner. Do not claim production multi-host readiness until service/bootstrap selection, lifecycle recovery, and outbox-based dispatch are implemented and tested.
9. Keep SQLite as the local single-host default until the PostgreSQL service path is fully integrated and operationally reviewed.

## Integration sequence

1. Unify the lease algorithm; retain tested compatibility wrappers and aliases.
2. Add cross-adapter tests proving the two public APIs initialize and operate against one schema and semantics, regardless of initialization order.
3. Keep PostgreSQL integration tests for concurrent acquisition, expiry takeover, same-owner expiry, stale renew/release, duration boundaries, and stale fenced writes.
4. The PlanningStore protocol is introduced in PR #45; the opt-in PostgreSQLContinuousPlanningEngine is delivered in PR #48.
5. Add service/bootstrap selection for PostgreSQL behind an explicit configuration switch, while preserving SQLite local use.
6. Add an outbox dispatcher and make planner-to-queue handoff recoverable across separate transactions. Preserve at-least-once semantics and idempotent consumers.
7. Continue exact-head CI with ephemeral PostgreSQL integration tests before proposing promotion.

## Acceptance criteria

- One authoritative scheduler lease algorithm and one shared duration policy.
- Both legacy APIs delegate to the same implementation and return documented compatible results.
- Stale generations cannot publish plan revisions or mutate protected scheduler state.
- The PostgreSQL planner store satisfies the expanded PlanningStore contract.
- The PostgreSQL engine is selected only through explicit, tested service configuration; SQLite remains covered.
- Durable outbox dispatch and failure recovery are tested before production-readiness is claimed.
- CI validates exact branch heads; no production-readiness claim is made from unit tests alone.

## Operational boundary

No production database has been provisioned and no cloud deployment is implied by these PRs. PostgreSQL support in the repository is an implementation and test capability that still requires trusted deployment configuration, backups, migrations, monitoring, and operational ownership before production use.
