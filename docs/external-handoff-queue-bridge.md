# External handoff to worker queue bridge

`ExternalHandoffQueueBridge` connects the validated external task envelope, durable handoff lifecycle journal, and SQLite worker queue.

## Trust boundary

The bridge requires a trusted `authenticated_actor_id` argument on every submission, plus three injected callbacks:

- `authenticate(actor_id)`: must return the literal boolean `True` only after validating the authenticated transport/session principal.
- `authorize(actor_id, task_request)`: must return the literal boolean `True` only when that actor may submit the requested task and project.
- `route_task_type(external_task_type)`: must map the external task type to a safe, registered worker queue task type. This is deployment policy; do not pass arbitrary client task types directly to a worker registry.

The bridge first requires an exact match between the trusted transport identity and the envelope's `actor_id`, then authenticates it before reading or creating a handoff record. A mismatch or failed authentication is rejected without persisting a handoff. Do not derive `authenticated_actor_id` from the untrusted envelope. Bind it to the actual server-verified session/token identity and authorization to server-side project/task policy.

## Submission lifecycle

1. Validate the envelope and persist its metadata/digest as `received`.
2. Authenticate and authorize; explicit denial moves the handoff to `blocked`.
3. Persist `authorized` before attempting queue insertion.
4. Resolve the external task type through the trusted worker-route policy, then enqueue the validated task using the stable key `handoff:<idempotency_key>`.
5. Persist `dispatched` after the queue accepts the task.

If queue insertion fails, the handoff remains `authorized` and can be retried. If the queue insert commits but the lifecycle update fails, retrying uses the same queue idempotency key and recovers the existing job rather than creating a duplicate. Authority is rechecked on retries.

## Guarantees and limits

- Duplicate submissions with the same envelope idempotency key do not create a second queue job. The bridge verifies that an existing queue record has the expected routed task type and exact safe payload before treating it as a replay.
- Each retry must still present a matching authenticated transport identity.
- Reusing a key with different envelope content is rejected by the handoff store.
- The journal stores only identifiers, state, and a digest; task objective and prompt live in the queue payload, so secure the queue database and backups accordingly.
- The journal and queue are separate SQLite databases. There is no cross-database atomic transaction and no exactly-once execution guarantee.
- This implementation is single-host. Multi-host production needs a shared transactional queue/journal or an outbox/inbox design on one transactional database.
- Task handlers must make external side effects idempotent; queue idempotency prevents duplicate enqueue, not duplicate side effects after worker lease expiry.
- The bridge also exposes `refresh_status(envelope, authenticated_actor_id=...)`. It looks up the job by its stable idempotency key and reconciles `dispatched/running/completed/failed` handoff states against the worker queue's authoritative record. It can repair the journal if queue insertion committed but the dispatch transition did not. Status reads require the same trusted identity and task authorization checks.

The bridge does not execute tasks, call model providers, or create billing events. A route such as `research.task -> ai.task` must be explicitly configured by the application and should only be used when the selected worker handler supports the request contract.

## Binding the bridge to the running worker service

Applications should prefer `WorkerService.create_external_handoff_bridge(...)`
over constructing the bridge with an arbitrary queue. The factory binds the
bridge to the exact `SQLiteTaskQueue` owned by the service dispatcher and
validates every resolved queue task type against that dispatcher's
`WorkerRegistry`.

If `task_type_routes` is omitted, the external task type must exactly match a
registered queue task type. If a mapping is supplied, every external type must
have an explicit mapping and the mapped type must already be registered.
Unknown or unregistered routes fail closed. Authentication and project/task
authorization remain injected by the hosting transport; the factory does not
invent an identity provider or grant access.

A successful submit can therefore be consumed by the same `WorkerService`
instance without manually copying jobs between queues. Status refresh still
requires the original authenticated actor and current authorization.

Concurrent submissions using the same idempotency key converge on the same
queue record: lifecycle compare-and-swap conflicts are re-read, and the winning
queue job is verified before returning it. This protects submission
idempotency; it does not promise exactly-once execution or make external
side-effects transactional.
