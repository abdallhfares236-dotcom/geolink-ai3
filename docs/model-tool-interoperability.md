# Provider-neutral model/tool interoperability

## Purpose

\`tool_interop.py\` is the first executable bridge between the reviewed \`ToolRegistry\` and provider-specific tool calling. It does not create an MCP network client or claim that a remote service is connected. It translates registered contracts and normalizes model-generated call envelopes; execution remains inside \`ToolExecutionEngine\`.

## Supported envelopes

- OpenAI Responses function tools and \`function_call\` / \`function_call_output\` items.
- OpenAI Chat Completions function tools and \`tool_calls\` / \`tool\` result messages.
- Gemini function declarations and \`function_call\` / \`function_response\` parts.

## Security invariants

1. The model may request a tool by name but cannot register a new tool.
2. Unknown tool names and malformed/non-object arguments are rejected before execution.
3. Dispatch always passes through the existing execution engine, preserving RBAC, live/mock mode, approval records, durable audit checks, and argument validation.
4. The adapter never reads credentials and never performs network access.
5. Provider call IDs may seed an idempotency key only for tools explicitly declared idempotent. The current execution engine's idempotency cache is process-local; this is not a distributed exactly-once guarantee.
6. Tool outputs are serialized back into the originating provider's response shape.

## Deliberate limitations

This increment is a local protocol adapter, not yet a remote MCP client, A2A transport, OAuth authorization server, or OpenAPI connector generator. Those require separate transport, identity, credential-vault, and lifecycle implementations. A protocol adapter must not be described as a live remote connection.

## Next integration stages

1. Add MCP client transport (stdio and Streamable HTTP) with protocol negotiation, \`tools/list\`, and \`tools/call\`; map discovered definitions to a quarantined proposal registry until reviewed.
2. Add remote agent discovery through A2A Agent Cards and task lifecycle, preserving tenant identity and authorization.
3. Add provider-specific \`generate_with_tools\` loops for Gemini and OpenAI Responses, with bounded rounds, call-count caps, deadlines, and tool-output correlation.
4. Add endpoint health probes that distinguish \`configured\`, \`reachable\`, \`degraded\`, and \`unknown\`; credential presence alone must never mean reachable.
5. Add connector contract tests and provider mocks before any live external side effect.

## Research basis

- MCP defines interoperable tool discovery and invocation over JSON-RPC, with client/server capabilities and transport separation: https://modelcontextprotocol.io/specification/2025-06-18
- OpenAI tool calling is an application-mediated loop: model request, application execution, tool output returned to the model: https://developers.openai.com/api/docs/guides/function-calling
- Gemini function calling likewise requires the application to execute the requested function and send the result back: https://ai.google.dev/gemini-api/docs/function-calling
- A2A standardizes capability discovery and task collaboration between independent agents: https://a2a-protocol.org/latest/specification/
