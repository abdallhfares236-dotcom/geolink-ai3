# GeoLink Tool Runtime

## Purpose

The tool runtime provides a small, explicit boundary between GeoLink orchestration and callable capabilities. Tools must be registered by trusted application code before they can be resolved or invoked.

## Components

- `ToolDefinition`: declarative metadata, input schema, required permission, approval flag, and idempotency declaration.
- `ToolRegistry`: stores tool definitions and optional trusted handlers. Registration never invokes a handler.
- `ToolRouter`: resolves only registered tool names.
- `ToolExecutionEngine`: validates arguments, checks role permissions and approval requirements, then simulates by default or invokes a trusted handler in explicitly selected live mode.
- `GeoLinkOrchestrator`: exposes `list_registered_tools()` and `execute_tool()` and creates a mock-mode engine by default.

## Safe default

`ToolExecutionEngine(registry)` uses `mode="mock"`. Mock mode does not invoke handlers and returns `status="simulated"`. The orchestrator also defaults to mock mode. Do not change production applications to live mode until each handler has been reviewed and its external effects, credentials, network access, and failure behavior are controlled.

## Permissions and approvals

Roles are currently an internal allow-list in `tool_runtime.py`. A tool declares one permission. Tools marked `requires_approval=True` require a durable approval record for live execution. The legacy `approved=True` argument is not an authorization credential. The caller must not accept an arbitrary model-generated approval flag as human consent.

## Input validation and audit

The registry rejects malformed object schemas and the engine validates JSON-compatible object arguments, required keys, property types, simple string limits/enums, numeric bounds, and maximum serialized input size. This is a deliberately small schema subset, not full JSON Schema.

Audit events are held in process memory and are bounded to the most recent 2,000 entries. Secret-like keys are redacted; raw argument values are not intentionally written to audit events. This is not durable audit storage.

Idempotency results are cached in process memory only. They do not survive restarts and are not safe as a distributed exactly-once mechanism.

## Execution boundary — important limitations

- Live handlers run directly in the current Python process.
- There is no subprocess/container sandbox, OS-level isolation, or network policy enforcement.
- `max_runtime_sec` is checked only after a handler returns. It cannot interrupt or kill a stuck handler and is not a hard timeout.
- The role map is not yet connected to authenticated user identities or the existing governance manager.
- The legacy `approved=True` argument is ignored as an authorization credential. Live sensitive execution requires an exact-bound durable approval record.
- The runtime does not yet provide durable queues, retries, distributed locks, or persistent execution state.

Never register model-generated code, arbitrary plugins, shell commands, or untrusted callbacks as live handlers. Before enabling untrusted or long-running execution, implement isolated workers (for example, short-lived containers or a separately managed worker service), enforce resource and network limits outside the Python process, and persist approvals, idempotency, and audit records.

## Minimal example

```python
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry

registry = ToolRegistry()
registry.register(
    ToolDefinition(
        name="demo.echo",
        description="A harmless demonstration tool",
        input_schema={
            "type": "object",
            "properties": {"message": {"type": "string", "maxLength": 100}},
            "required": ["message"],
            "additionalProperties": False,
        },
    ),
    handler=lambda message: {"echo": message},
)

# Safe default: handler is not called.
engine = ToolExecutionEngine(registry)
result = engine.execute("demo.echo", {"message": "hello"})
assert result["status"] == "simulated"
```

## Verification

The offline test suite covers registration, mock behavior, unknown-tool denial, permission and approval gates, schema validation, idempotency replay, redaction, and the orchestrator bridge. GitHub Actions is the authoritative test result for the branch. Live-mode tests use only harmless in-process test handlers; they do not establish sandbox security.


## Additional hardening

The registry snapshots and recursively freezes the declared input schema at
registration time. Later mutation of the caller's original schema cannot change
the registered contract. The schema returned by `list_tools()` is a detached,
JSON-compatible copy.

Unknown roles fail closed; they do not inherit the general role's permissions.
The approval argument must be an actual boolean, so truthy strings cannot act as
approval. A supplied idempotency key must be a non-empty string even when the
caller passes an empty value.

Live handler results must be finite JSON-compatible data and are capped at
64 KiB before being returned or cached. This protects the orchestration boundary
from unserializable and oversized result objects. These checks do not sandbox
the handler or impose a hard execution timeout.


## Durable audit storage

For deployments that need audit history across process restarts, configure a
`ToolAuditStore` and pass it to `ToolExecutionEngine(audit_store=...)`.
The SQLite store keeps bounded, redacted event details and never receives raw
tool argument values. Before invoking a live handler, the engine must persist a
`started` event; if that write fails, it refuses to invoke the handler.

If the handler has already completed but writing the final event fails, the
result reports `audit_persisted: false` and an audit warning. The side effect
may already have happened; this condition must be reconciled from the durable
`started` event and any external system's own state. SQLite remains a
single-host store, not a distributed audit service.


## Durable human approval workflow

Sensitive live tools require an approval store implementing exact-binding
request lookup, atomic pending-intent creation, and single-use consumption.
Callers must supply a trusted `actor_id`; this must come from the authenticated
application/session context, never from model-generated arguments.

When `execute(..., actor_id=<trusted-id>)` is called for a sensitive tool
without an approval request ID, the engine first looks for a still-valid
approved request bound to that exact actor, role, tool, arguments, and
tool-definition/schema. If found, it consumes the approval atomically and may
invoke the reviewed handler. Otherwise it atomically creates or reuses one
pending request and returns `status="approval_pending"` with the request ID.
No handler is invoked while the request is pending. Repeated identical proposals
reuse the same pending request; changed arguments or a changed tool contract
produce a different approval intent.

A trusted application service then calls
`AuthenticatedApprovalService.decide(request_id, decision="approve"|"reject")`.
The service resolves the approver only through an injected trusted identity
provider and requires an authenticated admin principal. The requester cannot
approve their own request. The legacy `approved=True` argument is never proof
of human consent.

Approval expires (default 15 minutes; maximum seven days), and consumption is
an atomic single-use transaction. SQLite uses an immediate write transaction
for single-host intent deduplication. PostgreSQL uses a transaction-scoped
advisory lock to serialize identical pending intents across independent worker
processes. Apply `migrations/20261223_postgres_tool_approvals.sql` before
selecting the PostgreSQL backend. Runtime startup does not run DDL.

The approval store persists digests, not raw tool arguments. The approval inbox
must not expose raw arguments or secrets. Mock mode remains non-effectful and
does not consume approvals. These mechanisms do not themselves authenticate
the requester; the application must supply a trusted actor identity.

## Shared PostgreSQL audit storage

The optional `PostgreSQLToolAuditStore` implements the same `record` and
`list_events` contract as the local SQLite store. It supports shared audit
history across processes and validates and redacts event metadata. Provision
the schema and immutability triggers with `migrations/postgres_tool_audit_store.sql`
before configuring the runtime store. Application startup does not attempt DDL;
PostgreSQL runtime credentials therefore need only the required table privileges.

Select a backend with `GEOLINK_AUDIT_BACKEND=auto|sqlite|postgresql`.
In `auto` mode, a PostgreSQL `GEOLINK_DATABASE_URL` selects PostgreSQL;
otherwise the durable SQLite file remains the default. Explicit PostgreSQL
mode fails closed when the URL is missing or not PostgreSQL.

The factory does not enable live tool execution or change the orchestrator's
mock-first default. Trusted application code must explicitly inject the
selected store into `ToolExecutionEngine(audit_store=...)`. The store disposes only engines it created itself. Schema initialization is
available as an explicit setup helper for tests and controlled migrations. Use
a least-privilege runtime role; a database owner can still alter schema or remove triggers.
