# Round 7 — Model systems and global connectivity

## Provider surfaces

The task model gateway and provider-neutral agent gateway are separate surfaces:

- Task model gateway: Gemini, OpenAI-compatible providers, Anthropic Messages, and Hugging Face Inference Router.
- Agent/tool gateway: OpenAI, Anthropic, Groq, DeepSeek, Hugging Face, and explicitly free-only OpenRouter routes.
- The existing Gemini agent adapter remains available through the established factory.
- Provider adapters return normalized model output and tool-call proposals. They never execute tools themselves.

Provider credentials are read only from deployment environment/secret bindings. They are never accepted from task payloads or model output. Gemini and Anthropic credentials use request headers, not URL query parameters.

## Approval and spending invariants

1. A provider/model must be explicitly present in a trusted task-scoped approval.
2. Paid inference requires the concrete agent budget guard.
3. The guard reserves against a trusted, unexpired price entry before dispatch and settles from normalized usage.
4. The checked-in `data/model_pricing.json` intentionally contains no prices. Until a reviewed, official-source price entry is added, paid inference fails closed.
5. A transport failure before any provider response can release a reservation. An HTTP error response, malformed response, or uncertain outcome retains the reservation for reconciliation.
6. Free-only OpenRouter is not a blanket permission to use arbitrary OpenRouter models; the exact model must be approved and end in `:free`.
7. No provider is silently substituted.

## Explicit provider fallback

`ProviderFallbackPlan` is a trusted deployment object, not task-payload data. It contains an ordered list of exact provider/model pairs and a maximum attempt count. Each pair must be included in the task approval. Fallback occurs only for errors explicitly classified as transient (connection errors, timeout, HTTP 408/429/5xx). Approval denials, budget failures, malformed tool proposals, and other policy errors stop immediately.

Every attempt requires an audit callback; production wiring must bind it to a durable recorder that raises or returns false on persistence failure. If audit persistence fails, the gateway stops before making the provider call. Each route must be constructed with its own provider approval, budget guard when paid, and idempotent usage recorder; a failed paid route does not transfer its reservation to another provider.

## Existing global API connector boundary

The repository already contains:
- `ApiIntegrationEngine` for OpenAPI 3.0/3.1 contract preview and validation.
- `SafeApiExecutor` for reviewed HTTPS operations, hostname allowlisting, DNS/IP checks, bounded responses, and deployment-bound secret references.
- `api_runtime_factory.py` for enabling only reviewed API bindings.

Discovery/preview is not activation. A connector still requires reviewed operation bindings, secret references, authorization, and the existing approval path before live execution. This slice does not claim automatic OAuth 2.1, GraphQL, gRPC, or MCP connector coverage.

## Evidence and remaining acceptance gates

This code slice is not a claim that Round 7 is complete. The following remain mandatory before declaring the round complete:

- Exact-head CI success and merge of the provider gateway, budget guard, pricing catalog, and fallback tests.
- A durable route-audit recorder and task-scoped approved-route storage for more than the existing free-only OpenRouter admin path.
- Production wiring of the required idempotent `usage_recorder` callback to `PostgreSQLUsageLedger.record` (or an equivalent durable store). The adapter now refuses construction without a usage recorder and records normalized token/latency metadata, including unknown usage for responses with ambiguous outcomes; the production factory still must supply the database-backed recorder.
- Human-reviewed deployment of any new schema or secret bindings; no paid approvals are created by this change.
- At least one real, human-approved provider call with recorded request, response, usage, reservation, settlement, and audit evidence.
- A controlled failure exercise proving approved fallback across two providers without policy bypass, untracked attempts, or premature reservation release; ambiguous upstream charges must remain reserved until reconciled.
- Scheduled repetitions on the current main commit, with evidence that a task was actually completed by a worker. An idle worker poll or successful CI run is not a completed production task.
- Measured model comparison/evaluation and durable transfer of learned skills into GeoLink workers.

## Safe defaults

No live provider calls, secret reads, production schema changes, provider approvals, budget increases, or automatic tool activations are performed by the code in this slice.
