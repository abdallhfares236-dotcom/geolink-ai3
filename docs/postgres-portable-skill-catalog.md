# PostgreSQL portable skill catalog

The portable skill lifecycle can use a shared PostgreSQL catalog so independent GeoLink hosts see the same staged skill revisions and activation state.

## Components

- PostgreSQLPortableSkillCatalog stores the skill identifier, SHA-256 digest, portable metadata, status, approval binding, monotonic version, and capability-denial flags.
- PostgreSQLPortableSkillLifecycle reuses the SkillRegistry approval service while persisting catalog transitions in PostgreSQL.
- The migration is migrations/20261223_portable_skill_catalog.sql. Runtime constructors do not apply production DDL; an operator applies the migration with a schema-owner role.

## Concurrency and integrity

- Staging uses INSERT ON CONFLICT plus SELECT FOR UPDATE, so concurrent hosts serialize changes to one skill row.
- Approval attachment uses compare-and-swap against the previous approval request identifier and exact content digest.
- Activation updates only the exact skill name, digest, request identifier, reviewer role, and quarantined status.
- Replacing a skill revision clears prior approval state and increments the catalog version.
- Deactivation returns the row to quarantine and clears the approval binding.
- A database CHECK constraint keeps tool_permissions_json empty and forbids network and code execution flags.

## Trust boundary

Portable instructions remain untrusted Markdown. The catalog records allowed-tools only as a request for review; it never grants those tools. Activation only allows approved instruction-context loading. GeoLink tool access remains controlled by independent server-side authorization and task-scoped approvals.

## Validation

The PostgreSQL 16 workflow verifies shared catalog transitions, concurrent idempotent staging, approval compare-and-swap, role binding, content-change invalidation, and instruction revocation. Tests use an isolated temporary schema and an authenticated test approval principal; no provider calls or production credentials are used.

## Operational limitation

The catalog is shared PostgreSQL state, but the current approval service may still use its configured approval-store backend (SQLite in the integration tests). Cross-store recovery and production identity-provider wiring remain separate acceptance requirements before this lifecycle is used across independent production hosts.
