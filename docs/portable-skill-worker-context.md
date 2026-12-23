# Portable skill context in PostgreSQL workers

Portable skill instructions are loaded into a worker's model context only when
all of the following deployment settings are explicitly enabled:

- `GEOLINK_QUEUE_BACKEND=postgresql`
- `GEOLINK_APPROVAL_BACKEND=postgresql`
- `GEOLINK_DATABASE_URL` points to the shared PostgreSQL database
- `GEOLINK_PORTABLE_SKILL_CONTEXT_ENABLED=true`

The PostgreSQL portable-skill catalog migration and the PostgreSQL approval
schema migration must already be applied. Worker startup checks the catalog
schema before registering handlers; it does not run migrations.

## Role targeting

A portable skill may set the string metadata field
`geolink.roles` in its `SKILL.md` frontmatter to a comma-separated list,
for example `researcher,planner`. When omitted, the skill is scoped to the
`general` role. A task receives only skills whose declared role matches its
registered worker role (or whose scope includes `general`).

## Trust boundary

- Only catalog entries with status `approved_for_context` are considered.
- The lifecycle loader re-reads the local `SKILL.md` and verifies its SHA-256
  against the approved catalog record on every task.
- A changed digest, revoked approval, invalid version, or invalid trust metadata
  fails closed before the model gateway is called.
- Instructions are serialized as untrusted reference data in the system prompt.
- `allowed-tools` metadata is not interpreted; tool permissions remain empty.
- No bundled scripts are executed, and portable context grants no network or
  code-execution permission.
- The number of skills and total context size are bounded.

This opt-in is not a production cutover by itself. It requires a deployed worker
with the PostgreSQL secrets and migrations configured, followed by end-to-end
runtime verification.
