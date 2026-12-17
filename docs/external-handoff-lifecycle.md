# Durable external handoff lifecycle

`ExternalHandoffStore` is a single-host SQLite journal layered after the versioned
external envelope contract. It persists only correlation/idempotency identifiers,
actor reference, task/project/type identifiers, a SHA-256 request digest, state, and
append-only transition events. It deliberately does not store objectives/prompts,
provider request/response bodies, credentials, or artifact contents.

## State machine

`received -> authorized -> dispatched -> running -> completed|failed|blocked|cancelled`

Receipt can also transition to `blocked` or `cancelled`; authorization can transition
to `blocked` or `cancelled`; dispatched/running can transition to terminal states.
Terminal states cannot be reopened. Every transition uses expected-state compare-and-swap
inside `BEGIN IMMEDIATE` and appends an event in the same SQLite transaction.

## Idempotency and governance boundaries

- Repeated receipt with the same idempotency key and same request digest returns the
  existing handoff; reusing a key with different content fails closed.
- A caller must authenticate the actor and make the authorization decision before
  requesting the `authorized` transition. The store does not authenticate or authorize.
- Event details accept only small structured identifiers/counters; no prompts, tokens,
  credentials, raw provider payloads, or arbitrary JSON are persisted.
- This journal records lifecycle facts; it does not execute work, implement retries,
  reserve budgets, or guarantee exactly-once external side effects.
- SQLite is single-host. A multi-host deployment requires a separate transactional
  backend and lease/locking design before claiming distributed coordination.
