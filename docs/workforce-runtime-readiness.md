# Governed workforce runtime readiness

`workforce_runtime_gate.py` combines five independent conditions before a specialist task can be considered ready:

1. The task type routes to the exact trusted worker registered in `WorkerRegistry`.
2. An injected lifecycle reader confirms both `staging_approved` and a valid complete hash chain for the worker's proposal.
3. An injected evaluation reader returns enough verified, non-mock evidence, a passing Wilson lower-bound threshold, at least one verified test record, and no failed verified tests.
4. An injected presence reader returns a matching live worker record with an unexpired lease (PostgreSQL epoch seconds or timezone-aware ISO-8601).
5. An injected approval verifier confirms the exact `(task_id, worker_id, task_type)` tuple against the authoritative approval store.

All four readers/verifiers are intentionally injected and must query authoritative stores; the lifecycle adapter must call `WorkforceLifecycleStore.verify_chain`, and the evaluation adapter must use the authoritative evaluation ledger. This module does not trust caller-supplied evidence dictionaries, booleans, provider configuration, task payloads, or model output. A missing store, adapter exception, malformed lease, or mismatched identity fails closed.

The result is a readiness assessment only. It does not claim or enqueue a task, call a provider, start a worker, approve a proposal, or activate executable code. A production caller must still perform its normal fenced queue claim and provider/tool authorization immediately before side effects; readiness is not a substitute for those runtime checks.

CI tests use a trusted in-process fixture and a fake approval verifier. They validate policy composition, not production worker uptime, PostgreSQL migration state, or a live provider call.


## PostgreSQL adapters and durable evidence

`postgres_workforce_readiness.py` supplies read-only adapters for the latest worker-presence lease, the complete lifecycle hash-chain verifier, and the exact task/provider-approval join for a queued task or an active fenced claim. It verifies the task's persisted task type and accepts only an unexpired, approved, free-only OpenRouter approval. The trusted registry route binds that task type to the exact worker identity.

`postgres_agent_evaluation_ledger.py` persists immutable evaluation evidence in `geolink_agent_evaluation_evidence`. Reports reuse the existing Wilson-bound policy and exclude mock and unverified evidence from promotion statistics. Verified records additionally require an injected independent evidence verifier; without one, verified writes are rejected. Only trusted internal evaluators may supply evidence references, and task payloads or model-generated claims are not proof.

Apply `migrations/20270101_agent_evaluation_evidence.sql` with a schema-owner role before using the durable ledger. The read-only preflight now includes this table whenever the free-model worker runtime is enabled; executive supervision retains its separate executive-schema contract. No runtime component applies the migration.

The current runtime gate still does not claim queue tasks or activate workers. A ready result is a precondition for a separately authorized dispatcher, not a dispatch receipt. Evaluation ledger writers, worker heartbeat processes, and the trusted lifecycle approval identity provider must be provisioned independently.


## Worker dispatcher integration

A worker is proposal-bound by setting `WorkerDefinition.workforce_proposal_id` to the exact executive workforce proposal ID. Such a worker cannot be placed in a `WorkerDispatcher` without an authoritative `WorkforceRuntimeGate` and a queue backend that supports fenced `release_claim`.

The production service builds the gate from the same PostgreSQL engine used by the durable queue, the workforce lifecycle store, worker presence, evaluation ledger and exact task-scoped provider approvals. The dispatcher checks readiness **after it obtains the task's fenced lease but before starting the handler, heartbeat thread or provider gateway**. The gate verifies the worker route, the proposal's complete hash chain and `staging_approved` lifecycle status, at least eight independently verified non-mock evaluation samples and the Wilson reliability bound, a live worker-presence lease, and the exact task's live free-only approval.

The approval adapter accepts either a still-queued task during read-only preflight or the exact task currently claimed by a worker, only while its database lease owner exists and its lease has not expired. This distinction is required because the runtime gate is deliberately called after the claim, not before it.

A blocked or unavailable gate releases the current claim using the same fencing token, restores the attempt counter (the handler has not started), records a bounded readiness reason, and delays the task briefly before another check. It does not call a model, fail the task, or consume an execution attempt. A stale lease cannot be released.

Workers without a proposal ID retain their existing registration path. Only newly proposed specialists are forced through the full workforce lifecycle. Do not attach a proposal ID until the independent staging evidence has been verified and a human reviewer has recorded `approve_staging`.

### Bootstrap constraint

Staging approval is necessary but not sufficient for dispatch. A new specialist still needs the required verified non-mock evaluation history, online presence and an exact task-scoped free-provider approval. Staging unit tests and mock acceptance runs do not count as non-mock production evaluation evidence. This keeps first-run bootstrap from being misrepresented as proven reliability; a separately governed probation policy is required before relaxing that threshold.
