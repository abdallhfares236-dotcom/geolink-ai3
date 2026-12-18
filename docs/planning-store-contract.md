# Planning Store Contract

## Purpose

GeoLink separates **planning metadata** from **task execution**. A PostgreSQL queue
can coexist with SQLite planning metadata in a local or transitional deployment,
but a shared queue alone does not make planner metadata multi-host safe.

The `PlanningStore` protocol in `planning_store.py` defines the persistence
boundary for goals, plan revisions, step-to-job mappings, inherited completions,
events, scheduler leases, and the transactional outbox. The execution queue
continues to own job state and the authoritative outcome of each step.

## Required invariants

1. Goal creation persists revision 1 and its creation event atomically.
2. Revision publication is compare-and-swap against the expected revision.
3. In PostgreSQL mode, scheduler owner and fencing generation are checked inside
   the same transaction as revision, job-mapping, and status writes.
4. Completed work is carried into a new revision in the same transaction as that
   revision and its planning event; its step definition cannot be rewritten.
5. Queue job state remains authoritative for step completion.
6. Queue enqueue and planner metadata are separate transactions. Stable
   team/run/step idempotency keys make enqueue retries converge on the same job;
   the design is at-least-once, not distributed exactly-once.
7. Outbox delivery is at-least-once; consumers and handlers must be idempotent.
8. SQLite remains supported for local single-host use. The existing
   `ContinuousPlanningEngine` keeps SQLite as its default.

## Current implementation

The PostgreSQL institutional state store now supports goals, revisions, events,
scheduler leases, outbox records, per-step job mappings, and inherited-completion
records. Fenced methods persist job mappings and status events only for the
current active revision and scheduler generation.

The opt-in `PostgreSQLContinuousPlanningEngine` consumes the formal
`PlanningStore` contract and the existing `AgentTeamManager` queue interface.
It builds plans outside the scheduler lease, rechecks the active revision before
publishing, and uses the existing deterministic queue idempotency key to recover
from an interruption between enqueue and mapping persistence.

This adapter is validated against a disposable PostgreSQL 16 service in CI.
It does not change the default SQLite engine or configure a production service.

## Remaining migration boundary

The outbox is available as a durable persistence primitive but is not yet the
dispatch transport for planner-to-queue handoff. Queue enqueue is still a
separate transaction; its deterministic idempotency key makes retries safe, but
there is no cross-database exactly-once guarantee.

The PostgreSQL planner is an opt-in backend class. Runtime/bootstrap selection,
production migrations, deployment, and operational monitoring remain separate
work. The default SQLite path remains available for local single-host use.

## Next migration slice

Wire the PostgreSQL planner into the supported control-plane service bootstrap
behind an explicit configuration switch, then add service-level recovery tests
and the durable outbox dispatcher. Keep the SQLite default until the complete
service lifecycle and failure-recovery suite pass against PostgreSQL.
