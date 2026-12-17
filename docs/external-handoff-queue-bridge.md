# External handoff to worker queue bridge

`ExternalHandoffQueueBridge` connects the validated external task envelope, durable handoff lifecycle journal, and SQLite worker queue.

## Trust boundary

The bridge requires two injected callbacks:

- `authenticate(actor_id)`: must return the literal boolean `True` only after authenticating the actor.
- `authorize(actor_id, task_request)`: must return the literal boolean `True` only when that actor may submit the requested task and project.

`actor_id` is an identifier, not proof of identity. Do not implement either callback by trusting envelope fields, request metadata, or client-supplied claims. Bind authentication to the actual transport/session identity and authorization to server-side project/task policy.

## Submission lifecycle

1. Validate the envelope and persist its metadata/digest as `received`.
2. Authenticate and authorize; explicit denial moves the handoff to `blocked`.
3. Persist `authorized` before attempting queue insertion.
4. Enqueue the validated task using the stable key `handoff:<idempotency_key>`.
5. Persist `dispatched` after the queue accepts the task.

If queue insertion fails, the handoff remains `authorized` and can be retried. If the queue insert commits but the lifecycle update fails, retrying uses the same queue idempotency key and recovers the existing job rather than creating a duplicate. Authority is rechecked on retries.

## Guarantees and limits

- Duplicate submissions with the same envelope idempotency key do not create a second queue job.
- Reusing a key with different envelope content is rejected by the handoff store.
- The journal stores only identifiers, state, and a digest; task objective and prompt live in the queue payload, so secure the queue database and backups accordingly.
- The journal and queue are separate SQLite databases. There is no cross-database atomic transaction and no exactly-once execution guarantee.
- This implementation is single-host. Multi-host production needs a shared transactional queue/journal or an outbox/inbox design on one transactional database.
- Task handlers must make external side effects idempotent; queue idempotency prevents duplicate enqueue, not duplicate side effects after worker lease expiry.
- The bridge does not execute tasks, call model providers, or create billing events.
