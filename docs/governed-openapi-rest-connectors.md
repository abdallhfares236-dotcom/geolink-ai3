# Governed OpenAPI / REST connector foundation

This change introduces the first executable connector protocol in GeoLink's
universal integration roadmap: **reviewed OpenAPI 3.x contracts with a guarded
HTTPS REST executor**.

## Lifecycle

1. Import a bounded OpenAPI document as untrusted data.
2. Parse supported operations without network fetching, code execution, or
   resolving external `$ref` values.
3. Register declarative tool contracts only. Registration does not attach a
   handler and does not make an operation executable.
4. An operator reviews an exact operation binding: HTTPS origin, allowed host,
   HTTP method, path template, argument allowlists, secret reference, and
   approval/idempotency policy.
5. The runtime binds only a previously registered contract to a trusted handler.
6. At execution, the governed tool runtime issues an unforgeable context. The
   executor validates role/actor authorization, exact host allowlist, DNS answers,
   pinned destination IP, bounded request/response sizes, timeout, and redirects.
7. Credentials are resolved server-side from an opaque secret reference. Raw
   credentials are never tool arguments or model-visible schema fields.
8. Mutating methods require durable single-use approval through the governed tool
   runtime before the executor is invoked.

## Explicit limitations

- This is an OpenAPI/REST foundation, not universal support for every protocol.
- It does not yet implement remote API discovery, GraphQL introspection, gRPC,
  MCP client connections, OAuth token refresh, or connector auto-generation.
- It does not accept arbitrary URLs or automatically activate uploaded API specs.
- External references are rejected rather than fetched.
- The secret resolver included here maps opaque references to deployment-provided
  environment variables. Production deployments should replace it with a real
  secret manager adapter and short-lived credentials.
- The executor is not a sandbox for arbitrary Python code; only reviewed
  declarative operations and trusted handlers are supported.
- The test suite uses injected DNS and transport fakes. CI does not call external
  APIs or use real credentials.

## Configuration contract

`GEOLINK_REVIEWED_API_BINDINGS_JSON` contains operator-reviewed operation
bindings. `GEOLINK_SECRET_BINDINGS_JSON` maps opaque references to environment
variable names. These are deployment-owned settings, never supplied by chat
content or an OpenAPI document.

Start with read-only GET operations. Enable a mutating operation only after its
tool contract requires approval and the durable approval backend is configured.
