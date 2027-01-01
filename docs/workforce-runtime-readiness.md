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

`postgres_workforce_readiness.py` supplies read-only adapters for the latest worker-presence lease, the complete lifecycle hash-chain verifier, and the exact queued-task/provider-approval join. It verifies the task's persisted task type and accepts only an unexpired, approved, free-only OpenRouter approval. The trusted registry route binds that task type to the exact worker identity.

`postgres_agent_evaluation_ledger.py` persists immutable evaluation evidence in `geolink_agent_evaluation_evidence`. Reports reuse the existing Wilson-bound policy and exclude mock and unverified evidence from promotion statistics. Verified records additionally require an injected independent evidence verifier; without one, verified writes are rejected. Only trusted internal evaluators may supply evidence references, and task payloads or model-generated claims are not proof.

Apply `migrations/20270101_agent_evaluation_evidence.sql` with a schema-owner role before using the durable ledger. The read-only preflight now includes this table whenever the free-model worker runtime is enabled; executive supervision retains its separate executive-schema contract. No runtime component applies the migration.

The current runtime gate still does not claim queue tasks or activate workers. A ready result is a precondition for a separately authorized dispatcher, not a dispatch receipt. Evaluation ledger writers, worker heartbeat processes, and the trusted lifecycle approval identity provider must be provisioned independently.
