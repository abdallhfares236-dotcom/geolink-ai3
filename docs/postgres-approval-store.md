# Shared PostgreSQL approval store

GeoLink now has a PostgreSQL implementation of the durable approval-store contract used by `AuthenticatedApprovalService`.

## What changed

- `PostgreSQLApprovalStore` implements request creation, authenticated administrative decisions, single-use consumption, bounded listing, and request lookup.
- `AuthenticatedApprovalService` accepts store implementations that satisfy the explicit durable-store method contract rather than requiring the SQLite concrete class.
- Portable-skill lifecycle integration tests now use the same PostgreSQL database for both the skill catalog and approval records.
- The migration is `migrations/20261223_postgres_tool_approvals.sql`; runtime constructors do not execute production DDL.

## Consistency and security

- Approval requests bind tool name, actor role, requester identity, canonical arguments digest, definition digest, and expiry.
- Decision and consumption paths lock the request row with `SELECT FOR UPDATE`.
- Consumption validates every binding and changes approved to consumed in one transaction, preventing concurrent replay across worker hosts.
- The authenticated facade continues to derive approver identity from a trusted principal provider and requires an authenticated admin.
- Public request listing omits argument and definition digests.
- No tool execution, provider call, network permission, or skill capability is granted by storing or consuming an approval.

## Validation

The PostgreSQL 16 workflow tests expiry, self-approval rejection, admin identity, exact binding mismatch, terminal rejection, bounded metadata, concurrent single-use consumption, and the complete portable skill lifecycle using the shared PostgreSQL approval store.

## Migration and rollout boundary

The migration provisions a new PostgreSQL table. Existing SQLite approval rows are not silently copied or deleted. A production cutover still requires an explicit backup, migration/import plan, database permission review, trusted identity-provider configuration, and rollback procedure. SQLite remains supported for local deployments and existing tests.
