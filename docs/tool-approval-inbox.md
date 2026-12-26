# Streamlit tool-approval inbox

The unified Streamlit app exposes a read-only inbox for durable tool approval
requests and approve/reject actions only when a trusted OIDC identity is present
and explicitly allowlisted.

Configure Streamlit authentication in the deployment's Streamlit secrets using
its supported `[auth]` OIDC configuration. Then set
`GEOLINK_TOOL_APPROVER_ALLOWLIST` to a comma-separated list of exact OIDC
subjects (preferred) or email addresses only when the OIDC provider explicitly supplies `email_verified == true`. Subjects must be stable identifiers using letters, digits, `.`, `_`, `:`, `@`, or `-`. The identity adapter ignores
role claims and never accepts an approver name or role from UI input. It requires
`is_logged_in == true`, a non-empty stable `sub`, and an allowlist match.

The inbox displays only request ID, tool name, requester ID, and expiry. Approval
records store digests rather than raw argument payloads. Approving a request does
not execute the tool; the executor must separately consume the exact-bound,
single-use approval for the same actor, tool, arguments, and definition.

For shared cloud workers, configure the PostgreSQL approval backend and apply
`migrations/20261223_postgres_tool_approvals.sql` with a schema-owner migration
role before startup. The application runtime must use a least-privilege role.
SQLite remains the local default. Without OIDC login and an explicit allowlist,
the inbox remains read-only and decisions fail closed.
