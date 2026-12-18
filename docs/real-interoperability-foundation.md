# Live provider, A2A lifecycle and durable coordination

This increment wires the previous interoperability foundation into real, explicitly authorized provider requests and durable worker infrastructure.

## Live adapters and durable execution follow-up

- `live_model_adapter.py` implements one-round network calls for Gemini native function calling and OpenAI-compatible Chat Completions endpoints (OpenAI, Groq and DeepSeek). Ollama is supported only through a loopback HTTP endpoint. Every live adapter requires `allow_live=True`, an explicit provider allowlist and caller-supplied or documented environment credentials. It performs no provider fallback and makes no calls at construction time.
- `provider_health_service.py` probes the provider's authenticated model-list endpoint with a bounded timeout, updates the shared health registry and exposes a route method that rejects providers not currently marked reachable.
- `a2a_client.py` now supports authenticated `message/send`, `tasks/get` polling with change callbacks and `tasks/cancel`. It uses polling, not server-sent-event streaming. Bearer credentials are injected by the application or a token callback; OAuth discovery and refresh protocol negotiation are not implemented.
- `durable_consensus.py` registers trusted proposer/reviewer/verifier workers, places their opinions on the supplied QueueBackend and reconstructs the final decision from durable queue results by run ID.
- `postgres_tool_execution_store.py` stores unique idempotency reservations, completed results and redacted audit events in PostgreSQL. Interrupted reservations remain `running` and fail closed; they are not automatically replayed because the external effect may already have occurred. Operators must reconcile them explicitly.
- The existing PostgreSQL task queue already supplies multi-host task dispatch, unique queue idempotency keys and fenced worker leases. The new tool store extends durable deduplication to external tool side effects.

## Provider coverage and limits

The live adapters cover the providers registered in the current model gateway: Gemini, OpenAI, Groq and DeepSeek, plus local Ollama. Other names in `ProviderRegistry` such as `mock`, `local` and `offline` are simulation/local execution modes, not remote model APIs. This is not universal connectivity to every model vendor or every SaaS service. Additional providers require a separately reviewed adapter and contract tests.

## Operational guarantees

- No paid request is made unless the caller explicitly enables live mode, allowlists the provider and supplies a credential. The code does not enable these options on its own.
- Provider health is based on a successful authenticated HTTP probe, not credential presence.
- A tool execution idempotency reservation prevents another worker from repeating the same declared-idempotent operation. An abandoned reservation remains blocked for manual reconciliation; this is safer than claiming exactly-once external side effects.
- A2A task updates are obtained by polling; streaming resubscription and OAuth discovery remain outside this increment.
- All new provider, A2A and consensus tests use local fakes; PostgreSQL store tests run only against the disposable CI test schema.



> Current implementation details, supported provider matrix, security boundaries and validation are maintained in [live-provider-a2a-and-durable-execution.md](live-provider-a2a-and-durable-execution.md).
