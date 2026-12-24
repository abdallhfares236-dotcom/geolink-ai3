# PostgreSQL evaluation outbox reliability

The worker evaluation outbox is durable and idempotent. Claims are leased and retried with bounded exponential backoff. After the configured attempt limit (default 8), an event moves to a dead-letter state and is excluded from normal claims.

Expired claims on a final attempt are also dead-lettered, so a worker crash cannot leave an event in an infinite reclaim loop. Raw exception text is not persisted: only a bounded exception class name is accepted.

Dead-letter replay is an explicit operator action. Requeue resets the attempt counter and writes an append-only operator audit row containing the operator ID and a machine-readable reason code. This mechanism records unverified worker outcome telemetry only; it does not activate skills, grant permissions, or authorize provider spending.
