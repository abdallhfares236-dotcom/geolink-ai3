# Planning Store Contract

## Purpose

GeoLink separates **planning metadata** from **task execution**. A PostgreSQL queue
can coexist with SQLite planning metadata in a local or transitional deployment,
but this is not multi-host-safe planning.

The `PlanningStore` protocol in `planning_store.py` defines the persistence boundary
for goals, plan revisions, events, scheduler leases, and the transactional outbox.
Both local SQLite and shared PostgreSQL implementations must satisfy this boundary
before the continuous planning engine can switch stores.

## Required invariants

1. Goal creation persists revision 1 and its creation event atomically.
2. Revision publication is compare-and-swap against the expected revision.
3. In PostgreSQL mode, scheduler owner and fencing generation are checked inside
   the same transaction as revision, event, and outbox writes.
4. Revisions are immutable; re-plans must not rewrite verified work.
5. Queue job state remains authoritative for step completion.
6. Outbox delivery is at-least-once; consumers and handlers must be idempotent.
7. SQLite remains supported for local single-host use until PostgreSQL parity is
   demonstrated using real PostgreSQL integration tests.

## Current migration boundary

The initial PostgreSQL institutional state store implements goals, revisions,
events, leases, and outbox operations. It does not yet implement per-step job
mappings and inherited-completion records required by `ContinuousPlanningEngine`.
This change introduces the formal contract and validator only; it does not switch
the active planner, claim PostgreSQL parity, or change the SQLite default.

## Next migration slice

Add shared persistence for step-to-job mappings and inherited verified completions.
Then atomically persist dispatch mappings, update revision status and event history,
and publish replans with CAS + fencing while preserving immutable completed steps.
Only after those operations and the full planner suite pass on disposable PostgreSQL
16 should the engine accept PostgreSQL PlanningStore as a runtime backend.
