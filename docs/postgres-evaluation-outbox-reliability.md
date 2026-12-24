# PostgreSQL evaluation outbox reliability

The evaluation outbox is durable and idempotent. Claims use leases, bounded exponential retry delays, and a per-event attempt ceiling. Events whose final claim expires after a worker crash are dead-lettered instead of being reclaimed indefinitely.

Failure metadata is restricted to a bounded exception class name; raw exception messages, credentials, and payloads are never persisted. Acknowledgement and failure recording require the current unexpired claim token.

Dead-letter replay is an explicit operator action. Requeue resets the attempt counter and records the operator identity and machine-readable reason in a PostgreSQL audit table with a foreign key to the outbox event. Database triggers reject updates and deletes to the audit history.

These records are unverified worker-outcome telemetry only. They do not activate skills, grant permissions, authorize provider spending, or change provider trust.
