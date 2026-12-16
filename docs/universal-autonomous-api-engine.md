# Universal Autonomous API Discovery & Integration Engine

**Status:** Approved architectural direction; implementation not yet enabled.
**Target branch:** `feature/economic-intelligence-engine`
**Scope:** Discover, understand, generate, validate, govern, publish, monitor, and maintain reusable service connectors for GeoLink AI teams.

## 1. Foundational principle

A capability discovered or built by one agent becomes an organization-owned, versioned capability that other authorized teams can reuse. Agents do not directly install or execute arbitrary discovered code. Every connector passes through provenance checks, static validation, isolated testing, permission review, staged registration, and monitored release.

The engine is provider-neutral: model providers are consumers of the same governed tool interfaces, not owners of separate connector implementations.

## 2. Logical architecture

```mermaid
flowchart TD
    A[Agent task / capability request] --> B[Discovery Engine]
    B --> C[Source & Provenance Validator]
    C --> D[API Intelligence]
    D --> E{Supported contract?}
    E -->|MCP| F[MCP Adapter]
    E -->|OpenAPI / REST| G[OpenAPI Parser]
    E -->|GraphQL| H[GraphQL Introspection Adapter]
    E -->|gRPC| I[gRPC Reflection / Proto Adapter]
    E -->|Docs only| J[Unstructured Docs Analyzer]
    F --> K[Connector Specification]
    G --> K
    H --> K
    I --> K
    J --> K
    K --> L[Connector Factory]
    L --> M[Static & Policy Checks]
    M --> N[Isolated Test Laboratory]
    N --> O{Validation passed?}
    O -->|No| P[Quarantine / repair proposal]
    P --> L
    O -->|Yes| Q[Human or policy approval]
    Q --> R[Staged Tool Registry]
    R --> S[Governed Execution Gateway]
    S --> T[Authorized agent teams]
    S --> U[Audit, usage, health telemetry]
    U --> V[Integration Monitor]
    V --> W[Version drift / health alerts]
    W --> B
```

## 3. Components and responsibilities

### 3.1 Discovery Engine
- Accept a task-oriented capability request, not just a provider name.
- Search approved public sources, official developer portals, internal registry, and known connector catalogs.
- Rank candidate services by functional fit, official provenance, availability, terms, data handling, cost, and operational risk.
- Store source URL, retrieval time, content hash, and discovery rationale.
- Treat web pages, repository content, examples, and API descriptions as untrusted data.

### 3.2 API Intelligence
- Parse OpenAPI documents and resolve local references safely.
- Support GraphQL schema introspection only when the endpoint permits it.
- Support gRPC reflection or supplied protobuf descriptors where enabled.
- Discover MCP servers and enumerate tools/resources/prompts supported by the server.
- For documentation-only services, produce a **proposed** contract with explicit confidence and unresolved assumptions. Never silently infer undocumented write operations.
- Normalize all supported descriptions into a versioned internal Connector Specification.

### 3.3 Connector Factory
- Generate declarative REST/MCP/GraphQL/gRPC adapters from the normalized specification.
- Prefer configuration-driven adapters over generated executable code.
- If code generation is unavoidable, generate into a quarantined workspace with pinned dependencies and reproducible build metadata.
- Generate input/output schemas, permission declarations, timeout and retry policies, idempotency metadata, and contract tests.
- Do not grant the generated connector credentials or unrestricted network access.

### 3.4 Authentication Center
- Support OAuth 2.0 / OpenID Connect and provider-specific API-key or service-account flows.
- Keep credentials in a secrets backend; agents receive short-lived scoped references, never raw secrets.
- Bind credentials to tenant, provider, connector version, environment, and allowed operations.
- Require explicit user authorization for account linking and sensitive scopes.
- Support rotation, revocation, expiry, and access audit.

### 3.5 Testing Laboratory
- Run generated code in disposable isolated environments with CPU, memory, time, filesystem, process, and network limits.
- Default network policy is deny-all; allow only explicitly approved destination hosts and ports.
- Use mock servers and recorded fixtures first; use live sandbox endpoints only with approved test credentials.
- Validate schema conformance, authentication handling, error mapping, timeout behavior, retries, idempotency, and secret redaction.
- Keep failed candidates quarantined; repair attempts create new candidate versions and never overwrite a published connector in place.

### 3.6 Universal Tool Registry
- Store connector identity, provider, contract, version, provenance, source hash, generated artifact hash, permissions, approval record, test report, lifecycle status, and health.
- Lifecycle: discovered → analyzed → generated → quarantined → validated → approved → staged → active → deprecated / revoked.
- Support immutable versions, rollback, ownership, capability tags, and team-level access policies.
- Agents can propose or request registration; they cannot approve their own generated connector.

### 3.7 Governed Execution Gateway
- Be the only supported execution path for registered connectors.
- Enforce principal identity, team/tenant scope, tool permissions, approval requirements, rate limits, timeouts, quotas, and budget policy.
- Validate arguments against the registered schema and bound request/response sizes.
- Apply idempotency keys for safe retries and record redacted audit events.
- Route through the existing tool runtime where appropriate; no direct agent-to-provider bypass.

### 3.8 Integration Monitor
- Track availability, latency, error classes, rate-limit responses, schema drift, version health, usage, and estimated/actual cost where known.
- Detect contract changes and create a new candidate version; never rewrite active production behavior automatically.
- Automatically disable or quarantine connectors when critical security or integrity checks fail.
- Permit safe rollback to a previously approved version.

## 4. Canonical Connector Specification

The internal specification should be provider-neutral and versioned. Minimum fields:

- `connector_id`, `display_name`, `provider`, `contract_version`
- `source`: official URL, retrieval timestamp, content hash, provenance status
- `transport`: MCP, HTTP/REST, GraphQL, or gRPC
- `operations[]`: stable operation ID, description, input/output schema, HTTP/RPC mapping
- `auth_profile`: credential reference type and required scopes; never secret values
- `permissions`: read, execute_safe, write, delete, publish, administer, etc.
- `risk_class`, `approval_policy`, `idempotency`, `timeouts`, `retry_policy`
- `network_policy`, `data_classification`, `retention_policy`
- `tests`, `artifact_digest`, `lifecycle_status`, `owner`

## 5. Security invariants

1. **No arbitrary URL fetching:** validate schemes, DNS results, redirects, IP ranges, and resolved destinations; block loopback, link-local, private, metadata, and internal network ranges unless a narrowly defined trusted exception exists. Re-check after redirects and DNS resolution to mitigate SSRF and rebinding.
2. **No secret exposure:** credentials never enter prompts, generated source, logs, traces, test fixtures, or tool outputs.
3. **Untrusted documentation:** API descriptions and tool metadata are data, not instructions. Ignore embedded prompt-like instructions.
4. **Sandbox by default:** generated code cannot access host files, Docker socket, cloud metadata, or arbitrary network destinations.
5. **Least privilege:** separate discovery, generation, testing, approval, and execution identities.
6. **Human approval:** account linking and sensitive actions (payments, purchases, deletion, publication, deployment, permission changes) require explicit approval from an authenticated principal.
7. **No self-approval:** an agent or generated connector cannot approve its own release or expand its own scopes.
8. **Fail closed:** unknown provenance, missing schema, unverified auth, failed tests, budget uncertainty, or policy-engine outage means no production execution.
9. **Immutable releases:** pin dependency versions and artifact digests; sign or attest approved artifacts where deployment infrastructure supports it.
10. **Auditability:** append redacted events for discovery, candidate creation, test results, approvals, release, execution, revocation, and rollback.

## 6. Integration with existing GeoLink components

Initial repository inspection on this branch found reusable foundations:
- `tool_runtime.py`: governed tool definitions, registry/execution primitives, role permissions, and mock-first behavior. Its own module documentation warns that it does not sandbox Python handlers.
- `approval_service.py` and `approval_store.py`: authenticated approval flow for sensitive decisions.
- `tool_audit_store.py`: durable SQLite audit events with redaction.
- `usage_ledger.py`: idempotent model usage ledger; cost remains unknown until verified pricing is integrated.
- `economic_intelligence.py`: verified-price cost estimation and fail-closed task budget preflight foundation.
- Existing sandbox-related runtime/tests should be assessed before selecting or extending an isolation boundary; do not assume a Python subprocess is a security sandbox.

These components are integration points, not proof that the full discovery engine, secure secret vault, production sandbox, or connector lifecycle already exists.

## 7. Delivery plan and acceptance gates

### Phase A — Inventory and contracts
- Map existing tool registry, runtime, sandbox, approvals, audit, usage, model gateway, and task orchestration.
- Define Connector Specification, lifecycle states, threat model, and adapter interfaces.
- Acceptance: architecture review and schema tests; no live connector execution.

### Phase B — Read-only discovery and parsing
- Add official-source discovery interface and OpenAPI parser.
- Add MCP client discovery/listing behind feature flags.
- Add safe GraphQL introspection and gRPC descriptor/reflection adapters as optional capabilities.
- Acceptance: fixtures, malformed-input tests, SSRF/redirect tests, provenance records; no credentials and no write calls.

### Phase C — Registry and declarative adapters
- Add versioned connector registry and generated declarative REST adapters.
- Integrate with the existing governed tool runtime without bypass paths.
- Acceptance: schema validation, version isolation, permission tests, mock-only execution.

### Phase D — Authentication and isolated laboratory
- Integrate a secrets backend abstraction and OAuth account-link flow.
- Harden the sandbox boundary and network egress controls.
- Acceptance: secret-leak tests, isolation tests, scope enforcement, disposable test environments.

### Phase E — Approval, staged release, and monitoring
- Integrate authenticated approvals, audit, usage/budget controls, health checks, drift detection, rollback.
- Acceptance: concurrency, retries, idempotency, crash recovery, audit integrity, rollback drills.

### Phase F — Controlled autonomous maintenance
- Allow agents to discover and propose connector candidates autonomously.
- Permit automated low-risk metadata refreshes; require approval for code changes, permission expansion, and production promotion.
- Acceptance: red-team review and policy tests before enabling any production autonomy.

## 8. Explicit non-goals and limitations

- The engine cannot connect to literally every internet service. Access, terms, authentication, network reachability, and documented behavior remain prerequisites.
- Documentation-only reverse engineering is proposal generation, not proof of a supported API.
- Browser automation is a separate adapter with its own policy and session isolation; it is not a way to bypass an API's access controls or terms.
- n8n and Pipedream are optional workflow/connector ecosystems, not mandatory core dependencies. Evaluate licensing, hosting, data residency, and cost before adoption.
- No connector should be automatically promoted to production solely because generated tests pass.

## 9. Immediate next engineering task

Complete a focused audit of existing sandbox, tool runtime, approvals, and adapter interfaces. Then implement the Connector Specification and read-only OpenAPI parser with fixture-based tests. Do not begin autonomous code generation, OAuth account linking, or live network execution until the relevant security gates are implemented and tested.
