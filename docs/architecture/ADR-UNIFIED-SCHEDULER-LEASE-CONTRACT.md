# ADR: Unified PostgreSQL Scheduler Lease Contract

- Status: Proposed
- Scope: PR #25 (`feature/postgres-institutional-state-store`) and PR #27 (`feature/postgres-fenced-planner-leases`)
- Date: 2026-12-18
- Safety: Documentation-only decision record; no schema or runtime behavior is changed by this ADR.

## Context

The two independent pull requests currently define the same PostgreSQL relation name,
`geolink_scheduler_leases`, with incompatible schemas.

### PR #25 — institutional state store

`postgres_institutional_state.py` creates:

- `scheduler_name VARCHAR(120) PRIMARY KEY`
- `owner_id VARCHAR(120) NOT NULL`
- `fencing_generation BIGINT NOT NULL`
- `lease_expires_at TIMESTAMPTZ NOT NULL`
- `updated_at TIMESTAMPTZ NOT NULL`

Its lease methods are `acquire_scheduler_lease`,
`renew_scheduler_lease`, and `release_scheduler_lease`.

### PR #27 — dedicated fenced lease store

`postgres_scheduler_lease.py` creates the same relation name with:

- nullable `owner_id`
- `fencing_generation BIGINT NOT NULL DEFAULT 0`
- `lease_until TIMESTAMPTZ`
- `heartbeat_at TIMESTAMPTZ`

Its public methods are `acquire`, `renew`, `is_current`, and `release`.

Both initializers use `CREATE TABLE IF NOT EXISTS`. That statement does not reconcile
an existing table's columns. Whichever implementation initializes first can therefore
leave the other implementation querying columns that do not exist. This is a runtime
compatibility defect, not merely naming duplication.

## Decision proposed

Adopt one canonical scheduler lease table and one behavioral contract. Prefer the
institutional state store's table shape because it is already part of the broader
control-plane persistence boundary and keeps ownership fields non-null.

Canonical relation:

```sql
CREATE TABLE geolink_scheduler_leases (
    scheduler_name VARCHAR(120) PRIMARY KEY,
    owner_id VARCHAR(120) NOT NULL,
    fencing_generation BIGINT NOT NULL CHECK (fencing_generation > 0),
    lease_expires_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
```

Canonical semantics:

1. All time comparisons and expiry calculations use the PostgreSQL database clock.
2. Acquiring an absent scheduler creates generation 1.
3. A different owner cannot acquire an unexpired lease.
4. Re-acquisition by the same owner while its lease is active preserves its generation
   and renews expiry; it does not mint a new fencing token.
5. Acquisition after expiry increments the generation exactly once while holding a
   row lock. A new owner always receives a strictly greater generation.
6. Renewal succeeds only for the matching scheduler, owner, generation, and a lease
   that is still unexpired. It must not revive an expired lease.
7. Release is conditional on scheduler, owner, and generation. A stale owner cannot
   release a newer owner's lease.
8. Every protected planner write validates the current owner and generation in the
   same database transaction as the write. A separate preflight check is insufficient.
9. Lease durations have one shared validation policy and one documented maximum;
   do not silently clamp invalid input in one adapter while rejecting it in another.
10. A fencing generation is an authority token, not an authentication secret. It must
    never be accepted from an untrusted task payload as proof of ownership.

## Integration plan

1. Keep PR #25 as the owner of the canonical table and its initialization.
2. Refactor PR #27's adapter to delegate to, wrap, or share the canonical implementation;
   it must not initialize a second schema under the same table name.
3. Standardize the adapter methods and result shape. Preserve compatibility wrappers
   only where callers already depend on the old names.
4. Add migration logic for databases that may already contain the PR #27 schema:
   inspect the actual columns first, acquire a migration lock, rename/copy data
   transactionally, preserve the highest generation, and verify row counts before
   committing. Never rely on `CREATE TABLE IF NOT EXISTS` as a migration.
5. Add PostgreSQL integration tests that initialize both adapters in both orders,
   assert identical schema, and exercise concurrent acquisition, expiry takeover,
   same-owner renewal, stale renewal, stale release, and protected-write fencing.
6. Only after those tests pass should the planner service consume the shared lease
   contract. SQLite remains a single-planner local/development mode until an explicit
   PostgreSQL planning-store adapter is implemented and tested.

## Acceptance criteria

- Exactly one definition and initializer for `geolink_scheduler_leases`.
- Both public adapters operate against the same columns and semantics.
- A stale generation can never publish a plan revision or mutate protected scheduler
  state, even if the stale process resumes after a pause.
- Integration tests pass against PostgreSQL, not only mocked connections.
- Existing SQLite planning behavior remains unchanged during the adapter migration.
- CI validates the migration path from each previously proposed schema.

## Risks and open questions

- Existing deployed databases may have either schema or no table. The migration must
  identify the source schema explicitly and refuse ambiguous states rather than
  guessing.
- If multiple services need distinct lease namespaces, encode that in
  `scheduler_name` or an explicit namespace column; do not create parallel tables.
- The current planner still uses SQLite metadata in its long-running service. A shared
  scheduler lease alone does not make planner state multi-host safe.
