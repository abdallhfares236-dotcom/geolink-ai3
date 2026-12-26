# Governed chat tool runtime

The Streamlit chat can opt into the governed tool path with
`GEOLINK_ENABLE_GOVERNED_MATH_TOOLS=true`.

When enabled, the agent receives only two explicitly registered, deterministic
mathematical tools: `describe_numeric_series` and
`compute_slope_factor_of_safety`. Their handlers execute through
`ToolExecutionEngine` in live mode, with a durable SQLite audit store at
`GEOLINK_TOOL_AUDIT_SQLITE_PATH` (default:
`workspace_data/tool_audit.sqlite3`).

The requester identity is derived only from an authenticated Streamlit OIDC
`sub` claim. If the user is not logged in or the subject is missing, the
governed engine fails closed. The selected agent role is checked against the
tool's least-privilege `execute_safe` permission.

Connectors (database, REST, filesystem, image generation) and portable skills
are intentionally not exposed in this mode. They must receive individual
declarative schemas, permission classifications, approval requirements and
reviewed handlers before being added. Sensitive tools must use the durable
human approval flow. This opt-in mode does not activate external side effects
or claim production/24x7 operation.

The default remains the existing application mode unless the environment flag
is explicitly enabled.
