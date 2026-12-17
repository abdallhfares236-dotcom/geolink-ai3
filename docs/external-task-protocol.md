# External task handoff contract (Phase C — contract only)

GeoLink's external handoff contract is versioned independently from the internal
`TaskRequest` contract. The current schema version is `1.0`.

## Request envelope

`ExternalTaskEnvelope` carries:
- `schema_version`, `correlation_id`, `idempotency_key`, `actor_id`, and timezone-aware `created_at`.
- A validated provider-neutral `TaskRequest` with its own task ID and idempotency key.
- References to input artifacts (references only; this module does not fetch files).
- bounded provenance metadata.

## Result envelope

`ExternalTaskResultEnvelope` carries:
- correlation and task IDs, status, completion timestamp, provider/tool identity.
- a bounded summary, output artifact references, usage measurements, provenance.
- a structured `ExternalTaskError` for failed outcomes.

## Security and delivery semantics

- Secret-like fields are rejected recursively in provenance. Usage accepts only measured token counters and latency; arbitrary provider payloads and cost claims are rejected.
- Envelopes contain references, not credentials, arbitrary callbacks, executable code,
  or raw provider payloads.
- `actor_id` is an asserted identity reference, not proof of identity. The module validates data only; an authenticated gateway must bind this field to the caller. It does not authorize tools,
  reserve budgets, dispatch jobs, or perform network I/O.
- Correlation and idempotency keys support deduplication at integration boundaries;
  they do not provide exactly-once execution for external side effects.
- SQLite remains a single-host queue. No multi-host delivery guarantee is claimed.

The next integration step is a durable handoff lifecycle that persists envelope receipt,
authorization decision, dispatch, attempts, provider/tool identity, and terminal result
under one correlation ID. Do not connect live external endpoints until authenticated
actor identity, approval storage, bounded timeouts, and budget enforcement are wired.
