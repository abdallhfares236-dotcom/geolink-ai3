# ADR: Unified PostgreSQL Scheduler Lease Contract

- Status: Proposed
- Scope: PR #25 (`feature/postgres-institutional-state-store`), PR #27 (`feature/postgres-fenced-planner-leases`), and the continuous-planning integration in PR #22
- Date: 2026-12-18
- Safety: This ADR records the current source-level contract and integration decision. It does not authorize merging or production database migration.

## Verified current state

The earlier draft of this ADR described two incompatible table schemas. That description is stale.

At the inspected PR heads:

- PR #25, `postgres_institutional_state.py` (blob `118712a63f8ac1edafa6089df9302e8343a5f068`), creates `geolink_scheduler_leases` with the canonical columns below.
- PR #27, `postgres_scheduler_lease.py` (blob `ca7c5456a103dc58e877b7fbb4b70681530d7df3`), creates the same table with the same column names and nullability.
- PR #27's `lease_until` and `heartbeat_at` are compatibility keys in the returned Python dictionary; they are not database columns.
- Both implementations use database-clock expiry and advance the fencing generation after an expired lease, including reacquisition by the same owner.
- PR #25's `publish_revision` validates scheduler owner and fencing generation in the same transaction as the protected plan revision write.
- PR #22's `ContinuousPlanningEngine` still persists planner metadata in SQLite. Its PostgreSQL queue is a separate execution backend; it does not make planning metadata multi-host safe.

Canonical table shape currently implemented by both PR #25 and PR #27:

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

The schema collision is no longer present at the inspected heads, but the implementations are still duplicated and their public contracts are not yet unified:

| Concern | PR #25 | PR #27 |
|---|---|---|
| Public acquire | `acquire_scheduler_lease(...)` | `acquire(...)` |
| Public renew | `renew_scheduler_lease(...)` | `renew(...)` |
| Public release | `release_scheduler_lease(...)` | `release(...)` |
| Current-owner check | enforced in protected write / lease methods | explicit `is_current(...)` |
| Lease duration | strict finite 1–300 seconds | finite then silently clamped to 1–3600 seconds |
| Return shape | institutional state result | canonical fields plus legacy aliases |

The duration mismatch is a real behavioral inconsistency. A caller supplying an excessive or too-short lease duration may be rejected by one adapter and silently normalized by the other. This must be standardized before treating the adapters as interchangeable.

## Decision

1. PR #25 remains the owner of institutional goal/revision/event/outbox persistence.
2. The scheduler lease behavior must have one implementation and one documented contract. PR #27 should become a thin compatibility facade or be refactored to reuse a shared implementation; it must not maintain a second independently evolving lease algorithm.
3. Preserve existing method names as compatibility wrappers during migration, but make them delegate to the canonical implementation.
4. Standardize lease duration validation to a strict finite range of 1–300 seconds. Reject invalid values; do not silently clamp.
5. Keep fencing generations positive and monotonically increasing after every expiry/takeover. Renewal and release must match scheduler, owner, and generation. Renewal must not revive an expired lease.
6. Every protected state mutation must validate the current owner and generation in the same database transaction as the mutation. A standalone `is_current` check is informational and must never authorize a later write.
7. Do not introduce a schema migration solely to reconcile the current PR #25/#27 heads: their inspected column layouts already match. If a deployed database is later found with the historical `lease_until`/`heartbeat_at` schema, add a separately reviewed, introspective, transactional migration that preserves the maximum generation and refuses ambiguous data. No deployed database with that historical schema has been established by this source review.
8. Do not claim multi-host planning until the planner's goals, revisions, events, and scheduler ownership are persisted through one PostgreSQL transaction boundary and the planner service uses it.

## Integration sequence

1. Unify the lease implementation and duration validation; retain tested compatibility wrappers.
2. Add tests proving both public adapters initialize and operate against the same schema and semantics, regardless of initialization order.
3. Add PostgreSQL integration tests for concurrent acquisition, expiry takeover, same-owner expiry, stale renew/release, duration boundaries, and stale fenced writes.
4. Introduce a planning-store protocol implemented by SQLite and PostgreSQL. Keep SQLite as the local single-host implementation.
5. Adapt the planning engine/service to use the injected planning store rather than directly opening SQLite connections.
6. Make plan revision publication, append-only event creation, and outbox insertion atomic under the same fencing check. Queue dispatch remains at-least-once; handlers must remain idempotent.
7. Run the full CI suite, including ephemeral PostgreSQL integration tests, on the exact PR head before proposing any promotion.

## Acceptance criteria

- One authoritative scheduler lease algorithm and one shared duration policy.
- Both legacy APIs delegate to the same implementation and return documented compatible results.
- Stale generations cannot publish plan revisions or mutate protected scheduler state.
- Planner metadata is no longer SQLite-only in the PostgreSQL multi-host mode.
- PostgreSQL integration tests exercise real transactions and concurrency, not only mocks.
- SQLite behavior and existing local workflows remain covered and unchanged.
- CI validates the exact branch head; no production-readiness claim is made from unit tests alone.

## Operational boundary

No production database has been provisioned and no cloud deployment is implied by these PRs. PostgreSQL support in the repository is an implementation and test capability that still requires trusted deployment configuration, backups, migrations, monitoring, and operational ownership before production use.
