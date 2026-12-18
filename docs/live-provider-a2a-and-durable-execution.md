# Live provider, A2A lifecycle and durable coordination

## Scope

This branch extends the interoperable tool foundation with explicit live adapters, health-gated routing, queue-backed agent consultation and PostgreSQL-backed tool idempotency. All tests use fakes or the isolated CI PostgreSQL schema. No provider API key or remote agent credential is included in the repository.

## Supported model providers

| Provider | Transport | Authentication | Notes |
|---|---|---|---|
| OpenAI | Chat Completions | `OPENAI_API_KEY` | Function tools |
| Groq | OpenAI-compatible Chat Completions | `GROQ_API_KEY` | Uses `https://api.groq.com/openai/v1`; default model `openai/gpt-oss-120b` |
| DeepSeek | OpenAI-compatible Chat Completions | `DEEPSEEK_API_KEY` | Function tools |
| Gemini | Native `generateContent` | `GEMINI_API_KEY` / `GOOGLE_API_KEY` header | Function declarations and function responses |
| Anthropic Claude | Native Messages API | `ANTHROPIC_API_KEY` | `tool_use` / `tool_result` |
| Hugging Face Inference Providers | OpenAI-compatible Chat Completions | `HF_TOKEN` | Model ID must include a pinned provider suffix, e.g. `model-id:provider`; automatic provider routing is rejected |
| Ollama | OpenAI-compatible local Chat Completions | None | HTTP restricted to loopback addresses |

Mock, local and offline entries in `ProviderRegistry` remain simulation/execution modes, not remote vendor APIs. Hugging Face's router can select/retry providers automatically by default; GeoLink requires the explicit provider suffix to preserve its no-hidden-fallback policy.

### Live call policy

`LiveModelToolAdapter` performs no network request at construction. It requires `allow_live=True`, a non-empty explicit provider allowlist and credentials for remote providers. Each generation round makes one request to the selected provider; failures do not switch vendors. Provider HTTP errors never include response bodies or credentials in surfaced exception strings.

`ProviderHealthService` probes authenticated model-list endpoints with bounded timeouts. It distinguishes missing credentials from reachable/degraded endpoints and feeds `choose_route`. A successful probe is a momentary signal, not a guarantee that the next generation request will succeed.

`GovernedModelToolService` composes health probes, capability fit, weighted routing, `LiveModelToolAdapter`, `ModelToolLoop`, and `ToolExecutionEngine`. Its `register_worker` method registers the service as a queue worker. The unbudgeted `register_worker` path is restricted to local Ollama. Paid providers are rejected there and must use `register_budgeted_worker`, which wraps the worker with the existing `create_budgeted_model_task_handler`, `TrustedProviderApproval`, `ProviderRegistry` and `BudgetLedgerBackend`. It reserves a trusted quote before the model call and settles against a trusted usage resolver after success; the host must supply those callbacks and configure project/run budgets. The PostgreSQL budget ledger is available for multi-host operation. Worker lease checks run before/after model requests and before/after tool dispatch. The service never performs automatic provider fallback. No paid account or quote is assumed.

## A2A client lifecycle and authentication

`A2AClient` discovers the Agent Card and chooses a same-origin JSON-RPC interface. It supports legacy 0.2-style method names and A2A 1.0 PascalCase method names based on `supportedInterfaces.protocolVersion`:

- Send message: `message/send` or `SendMessage`
- Read task: `tasks/get` or `GetTask`
- Cancel task: `tasks/cancel` or `CancelTask`

The client can poll task state, report distinct updates through `on_update`, stop on terminal states, and return a deadline result. For A2A 1.0 it also supports bounded SSE `SubscribeToTask` streams with event-size, event-count and time limits. The client validates the Agent Card security declaration and supports bearer tokens supplied directly or through a token callback, OAuth2 client credentials via the provided token provider, and declared API keys in HTTP headers (query-string and cookie API keys are rejected). `OAuth2ClientCredentials` provides in-memory OAuth 2.0 client-credentials token acquisition and caching for services that support that grant. Credentials are never persisted or logged.

Not implemented in this increment: interactive authorization-code/OIDC browser flows, mTLS, API-key query/cookie schemes, task push-notification configuration and cross-origin interface allowlists. OAuth client-credentials and caller-supplied bearer tokens are supported; full OAuth/OIDC discovery and browser login are not claimed.

## MCP client

`MCPClient` supports stdio (explicit argv, `shell=False`) and Streamable HTTP request/response transport with session propagation. HTTP supports a caller-supplied bearer token or token callback, no redirects, HTTPS or loopback-only HTTP. Discovered tools are quarantined; they cannot be called until explicitly approved. `MCPToolBridge` can register an approved remote tool into the local `ToolRegistry` with approval required on every governed execution and idempotency disabled by default. Refreshing the server tool inventory clears approvals, so previously registered bridge handlers become non-executable until reviewed and approved again. The HTTP SSE parser currently accepts the final JSON-RPC data event; multi-event MCP server streams and resumable stream IDs are future work.

## Durable multi-agent consultation

`DurableConsensusCoordinator` registers proposer, reviewer and verifier as distinct trusted workers, creates a team plan through `AgentTeamManager`, and enqueues all three opinions through the supplied `QueueBackend`. `collect(run_id)` reconstructs the consensus from persisted queue results, so the coordinator does not need the original in-memory process. Approval requires all three roles to approve; mixed results remain revision-required. Worker callback functions are trusted application code and must be registered by the host.

The existing PostgreSQL task queue supplies multi-host task claims, leases and task-level idempotency. The consensus coordinator uses it through the queue backend; it does not create a parallel queue.

## Distributed tool idempotency and audit

`PostgreSQLToolExecutionStore` implements the audit and idempotency interfaces accepted by `ToolExecutionEngine`. It creates two tables in the configured PostgreSQL schema:

- `geolink_tool_execution_idempotency`: a unique SHA-256 key, tool name, canonical argument hash, state and stored result.
- `geolink_tool_audit_events`: redacted structured audit events.

`ToolInteropAdapter` derives a stable idempotency key from durable worker job ID, tool name and canonical arguments for declared-idempotent tools. This remains stable even if a provider returns a different call ID after a worker restart.

A reservation progresses from `running` to `completed` or `failed`. If a worker crashes after a side effect may have occurred, the row stays `running` and retries are rejected. It is not automatically expired/reclaimed because doing so could repeat an external side effect. An operator must inspect the external system and call the explicit `reconcile` method to mark a known result completed/failed. This is at-most-one-attempt protection for a key, not a claim of exactly-once delivery or exactly-once external side effects.

Use `store.create_tool_execution_engine(registry, mode=..., approval_store=...)` to construct an engine wired to the same durable store for audit and idempotency. No production database migration was run in this work.

## Validation and boundaries

- Tests mock all provider HTTP requests and A2A/MCP endpoints.
- PostgreSQL tests run only when `GEOLINK_TEST_POSTGRES_URL` is supplied by CI and create a disposable per-test schema.
- No provider credentials, live paid API calls, remote agent calls, deployments, production migrations or main-branch changes were performed.
- Live connectivity is implemented but cannot be declared operational until the host supplies valid provider credentials, allowlists, budget callbacks and reachable network access. External endpoints were not called in this engineering round.
- Provider support is finite and explicit: it covers the providers registered above, not every model vendor or arbitrary SaaS API.
