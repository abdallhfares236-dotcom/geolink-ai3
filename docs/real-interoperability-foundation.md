# Real tool and agent interoperability foundation

This increment adds five connected, deliberately bounded foundations:

1. **MCP client** — JSON-RPC initialization, protocol-version negotiation, tool listing and invocation over stdio or constrained Streamable HTTP. Remote tools remain quarantined proposals; listing never mutates the local ToolRegistry.
2. **A2A client** — discovers the well-known Agent Card and submits a JSON-RPC `message/send` request. It validates the advertised endpoint origin and blocks redirects. Streaming task updates, cancellation, task polling, OAuth discovery and remote-agent trust onboarding remain future work.
3. **Provider health and routing** — separates configured credentials from reachable/degraded/unknown health. Routing requires a successful probe, explicit allowlisting, capability fit and an available budget. Score: 0.35 quality + 0.30 reliability + 0.15 capability fit + 0.10 latency efficiency + 0.10 economic efficiency.
4. **Model/tool loop** — bounded orchestration over an injected provider-generation adapter. Calls are dispatched only through `ToolInteropAdapter` and `ToolExecutionEngine`, with limits on rounds, tool count and elapsed time.
5. **Multi-agent review** — proposer, reviewer and verifier produce structured decisions and evidence. Approval requires unanimity; rejection is fail-closed; mixed approve/revise outcomes require revision or an explicit adjudicator.

## Security and operational boundaries

- Stdio commands are explicit argv with `shell=False`.
- HTTP transports accept HTTPS, or HTTP loopback only, and reject redirects.
- Bearer credentials are injected by the caller; no secrets are read from payloads, logged, persisted or discovered automatically.
- MCP-discovered tools are not executable until application review registers them in the trusted registry.
- Model output cannot bypass RBAC, approval, schema validation, mock/live mode, idempotency policy or audit behavior.
- The model loop is a provider-neutral controller, not yet a concrete OpenAI Responses/Gemini HTTP adapter. Provider-specific `generate_with_tools` implementations are still required to close the live model-to-tool-to-model cycle.
- A2A discovery and one-shot message submission are implemented; full task lifecycle, streaming, authentication profile negotiation and trust policy remain follow-up work.
- Health probe callbacks must themselves use bounded provider-specific requests. A configured API key is not proof of reachability.
- Tool engine idempotency remains process-local unless a durable shared store is injected; no exactly-once external side-effect claim is made.
- No provider secrets, paid calls, deployment, production database migration or main-branch write was used.

## Validation

Run `python -m compileall -q .` and `python -m pytest -q`. Dedicated tests use in-memory fakes and do not contact external providers or agents.
