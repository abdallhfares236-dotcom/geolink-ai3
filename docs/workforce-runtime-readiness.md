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
