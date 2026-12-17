# GeoLink AI — Architecture Blueprint v1.0

**Status:** Architecture baseline / implementation contract (draft, subject to ADRs)  
**Target horizon:** 2030  
**Repository branch:** `feature/economic-intelligence-engine`  
**Rule:** This document defines the target architecture. It does not claim that every listed capability is implemented.

## 1. Product vision

GeoLink AI is an autonomous AI organization: a governed, multi-model, multi-team system that accepts objectives, decomposes them into projects and durable workflows, selects agents/models/tools, executes work, preserves institutional knowledge, evaluates outcomes, and improves capabilities through controlled releases.

The 2030 horizon is a design target, not a claim that future capabilities already exist.

## 2. Governing principles

1. **Provider independence:** agent logic depends on internal contracts, not a single model vendor.
2. **Modular monolith first:** begin with clear module boundaries in one deployable application; split services only when scale, security isolation, or independent operations justify it.
3. **Durable execution:** long-running work survives worker/process restarts through persisted workflow state and idempotent activities.
4. **Least privilege:** users, agents, teams, connectors, and workflows receive only explicit permissions.
5. **Capability reuse:** approved tools and skills are versioned and shared through a governed registry.
6. **Evidence-based evolution:** generated changes are isolated, tested, evaluated, reviewed, and promoted through a release process.
7. **Cost governance:** every paid model/tool action is subject to budget preflight, reservation, usage reconciliation, and audit.
8. **Source provenance:** memories and derived knowledge retain source references, versions, timestamps, and access controls.
9. **Portable infrastructure:** local development and cloud deployment use replaceable adapters and environment-driven configuration.
10. **Human authority:** sensitive actions and production policy changes require explicit approval.

## 3. Twelve logical systems

| # | Logical system | Core responsibilities |
|---|---|---|
| 1 | Leadership and governance | Goals, policies, priorities, approval rules |
| 2 | Central orchestrator | Planning, decomposition, assignment, retries, escalation |
| 3 | Agent teams | Research, engineering, data, design, quality, operations, integration |
| 4 | Model gateway | Provider adapters, routing, fallback, capability and cost policy |
| 5 | Universal integration engine | Discovery, protocol analysis, connector generation, validation, registry |
| 6 | Execution engine | Tool runtime, workers, isolated code execution, job lifecycle |
| 7 | Institutional memory | Session, agent, project, organization, and historical knowledge |
| 8 | Project management | Objectives, projects, tasks, milestones, dependencies |
| 9 | Evaluation laboratory | Quality, safety, reliability, performance and regression tests |
| 10 | Controlled evolution | Experiments, candidate changes, release gates, rollback |
| 11 | Security and identity | Authentication, authorization, secrets, audit, policy enforcement |
| 12 | Cloud foundation | Database, queues, object storage, networking, deployment, observability |

These are logical boundaries, not a mandate to deploy twelve microservices at the beginning.

## 4. High-level architecture and internal contracts

All modules communicate through versioned internal contracts. Initial contracts should be Python protocols/Pydantic models and documented JSON schemas; external HTTP APIs are exposed through FastAPI where needed.

Core contracts:
- `GoalRequest`: organization, actor, objective, constraints, deadline, budget and approval context.
- `ProjectPlan`: milestones, tasks, dependencies, acceptance criteria, risk register.
- `AgentSpec`: role, version, model capability requirements, tool scopes, memory scope, limits.
- `ModelRequest/ModelResponse`: task class, modality, context limits, provider-neutral messages, usage, finish state.
- `ToolSpec`: identity, version, protocol, operations, JSON input/output schemas, auth reference, scopes, risk class, limits, provenance, test evidence.
- `ToolExecutionRequest/Result`: actor, agent, project, idempotency key, deadline, bounded input, output reference, usage and audit correlation.
- `WorkflowState`: durable status, checkpoints, retries, signals, approvals, compensation and result references.
- `EvaluationReport`: dataset/version, metrics, thresholds, evidence, reviewer and decision.
- `ApprovalRequest/Decision`: action, resource, risk, requested scopes, expiry, approver, decision and audit reference.

All contracts are versioned; breaking changes require migration plans and compatibility tests.

## 5. Universal Integration Engine

### Lifecycle

1. Accept a capability request and clarify required outcome and risk.
2. Discover candidate services from trusted catalogs, official documentation, user-provided URLs, or approved search sources.
3. Fetch documentation with URL, redirect, DNS, IP-range, content-size and content-type validation.
4. Detect protocol and import MCP, OpenAPI, GraphQL schema/introspection, gRPC descriptors/reflection when enabled, Postman collections, SDK metadata, or carefully sourced unstructured documentation.
5. Normalize discovered operations into a provider-neutral `ToolSpec`.
6. Prefer an existing verified connector; otherwise generate a minimal connector or MCP adapter.
7. Run static analysis, dependency/license checks, schema validation, contract tests, negative tests and sandboxed integration tests.
8. Apply risk classification, scope review and explicit authorization.
9. Publish an immutable connector version to the registry with provenance and test evidence.
10. Monitor health, API drift, latency, failures, rate limits and cost; deprecate or quarantine unsafe/broken versions.

### Protocol strategy

- MCP: shared tool discovery and invocation boundary; not a replacement for every underlying API.
- OpenAPI/REST: first generated-connector target.
- GraphQL: schema introspection where enabled and authorized.
- gRPC: descriptors/reflection only where exposed; otherwise require supplied proto/descriptors.
- Browser automation: last-resort adapter for permitted user-facing workflows, never a bypass for access controls or anti-abuse protections.

### Universal Tool Specification (minimum fields)

`tool_id`, `display_name`, `provider`, `version`, `protocol`, `base_origin`, `operations[]`, `input_schema`, `output_schema`, `auth_scheme`, `secret_reference`, `scopes[]`, `risk_class`, `rate_limits`, `cost_policy`, `timeouts`, `idempotency_support`, `provenance`, `test_evidence`, `lifecycle_state`, `created_at`, `updated_at`.

Never store raw secrets in the registry or ToolSpec. Store references to a secrets backend.

### Connector trust states

`discovered → analyzed → generated → quarantined → tested → approved → active → deprecated/revoked`.

Generated connectors are untrusted until approved. Test success alone does not grant production permissions.

## 6. Agent organization and orchestration

The orchestrator creates teams dynamically from task requirements. Team templates may include lead, architect, implementer, researcher, tester, reviewer, and documenter, but roles are instantiated only when useful.

Each agent has:
- immutable identity and version;
- declared capabilities and allowed model classes;
- explicit tool scopes and project/organization boundary;
- bounded memory access;
- task, token, time and cost ceilings;
- evaluation history and audit trail.

LangGraph or an equivalent graph runtime may manage bounded agent decision flows. A2A may be used for interoperable agent-to-agent communication when independent agents/services require it. Framework selection remains an adapter decision, not a core-domain dependency.

## 7. Model Gateway

The gateway exposes one internal interface over multiple providers and local models. Routing considers task class, modality, context window, quality evidence, availability, latency, privacy constraints, region, rate limits and total estimated cost.

Fallback is permitted only when the alternate model satisfies the task's minimum capability and policy requirements. Provider errors, retries, token usage and model versions are recorded.

LiteLLM may be evaluated as an implementation adapter; the internal model contract must remain provider-neutral.

## 8. Data and memory architecture

PostgreSQL is the initial source of truth for transactional entities. Start with PostgreSQL-native full-text search and evaluate pgvector for embeddings when justified. Redis is optional for ephemeral cache, rate limiting or coordination; it is not the authoritative store for durable workflow state. S3-compatible object storage holds artifacts, datasets, logs and large outputs.

Primary entity groups:
- tenancy/identity: organizations, users, memberships, roles, permissions;
- goals/projects: strategic_goals, projects, tasks, milestones, dependencies;
- agents: agents, agent_versions, teams, team_memberships, agent_runs;
- execution: workflow_runs, task_assignments, tool_executions, approvals;
- models: model_providers, model_catalog, model_evaluations;
- integration: integrations, api_specs, connectors, connector_versions, tool_registry, tool_permissions;
- memory: memory_records, knowledge_documents, decisions, source_references;
- quality/evolution: evaluations, experiments, releases;
- governance/finance: secrets_metadata, audit_logs, usage_events, budget_reservations, budget_settlements.

All tenant-owned rows carry organization scope. Enforce tenant isolation in repository/query layers and, where appropriate, PostgreSQL row-level security. Use UUID identifiers, UTC timestamps, migrations, foreign keys, indexes and retention policies.

Memory tiers: session, agent, project, organization and historical. Retrieval must enforce permissions before semantic ranking and retain source provenance; generated summaries never replace original source records.

## 9. Durable execution and accounting

Temporal is the preferred candidate for durable, long-running workflows. Existing queue/worker components remain in place until a measured migration decision is made. Do not introduce Temporal and Redis as competing sources of truth.

Activities must be idempotent or use durable idempotency keys. External side effects require explicit retry/compensation semantics. Persist checkpoints and artifact references; support pause, resume, cancel, timeout, escalation and human approval.

Paid model/tool operations must use a transactional budget lifecycle:
1. estimate using verified prices and conservative token ceilings;
2. atomically reserve task/project/organization budget;
3. invoke provider with correlation and idempotency metadata where supported;
4. reconcile actual usage and provider-reported charges;
5. release unused reservation or record overage according to policy.

Unknown price, missing budget, failed reservation or untrusted usage policy means fail closed for paid calls. The current economic intelligence module is only a pricing/preflight foundation until reservation and settlement are implemented.

## 10. Security and safety boundaries

- Central policy enforcement for user, agent, tool, project and organization scopes.
- OAuth 2.1/OIDC where supported; API keys stored only in a secrets manager.
- Never expose secrets to model prompts, tool schemas, logs or generated code.
- Treat remote documentation, tool output and retrieved content as untrusted data, not executable instructions.
- SSRF defenses: allowlist schemes, resolve and validate every redirect and DNS result, block loopback/private/link-local/metadata IP ranges, defend against DNS rebinding, and apply outbound network egress controls.
- Sandboxes use non-root users, read-only base filesystems, resource quotas, syscall/network restrictions and disposable workspaces.
- Dependency pinning, SBOM/license checks, static analysis and vulnerability scanning for generated connectors.
- Human approval for destructive, financial, external publication, deployment, permission-changing and other high-impact actions.
- Append-only audit events with secret redaction and correlation IDs.
- Separate development, test and production credentials and environments.

## 11. Evaluation and controlled evolution

Every agent, model route, connector and workflow has measurable acceptance criteria. Evaluation datasets and results are versioned. Improvements run in isolated branches/environments, pass unit/integration/security/regression and benchmark gates, then require the designated approval before release. Production monitoring supports rollback and quarantine.

The evolution engine cannot grant itself permissions, access production secrets, weaken policy, or promote its own production release.

## 12. Deployment evolution

- **Local MVP:** one application, PostgreSQL, local object storage adapter, bounded workers, mock providers.
- **Cloud MVP:** managed PostgreSQL, object storage, secret manager, separate worker process, backups and monitoring.
- **Multi-team scale:** independently scale workers and selected modules; add durable workflow orchestration when operationally justified.
- **Multi-region:** only after explicit availability, data-residency, recovery-point and recovery-time requirements exist.

Docker is suitable for packaging. Kubernetes is an optional later orchestration layer, not a prerequisite for the MVP.

## 13. Delivery phases and exit criteria

| Phase | Deliverable | Exit criteria |
|---|---|---|
| 0 | Repository baseline and architecture contracts | Existing tests pass; branch/release strategy documented |
| 1 | Institutional core | Project/task persistence, tenancy boundary, audit and migrations tested |
| 2 | Model gateway and economics | Provider-neutral calls, routing tests, transactional budget reservation and reconciliation |
| 3 | Integration foundation | OpenAPI parser, MCP client, ToolSpec, registry, secure fetch and mock tests |
| 4 | Connector factory/lab | Generated REST connector passes schema, security and sandbox tests before approval |
| 5 | Agent teams | Dynamic team plans, scoped tool access, evaluation and reproducible runs |
| 6 | Durable operations | Pause/resume/retry/recovery/idempotency and long-running workflow tests |
| 7 | Controlled evolution | Isolated experiments, approval gates, canary, rollback and audit |
| 8 | Scale and resilience | Load, backup/restore, disaster recovery and tenant-isolation tests |

No phase is considered complete based on a UI demonstration alone. Each requires automated tests and evidence.

## 14. Initial implementation priorities

1. Preserve and understand the existing runtime, approval, audit, usage-ledger, team coordinator and worker modules.
2. Resolve current CI failures before adding more runtime complexity.
3. Define versioned Pydantic contracts and architecture decision records.
4. Complete transactional budget reservation and usage settlement before enabling paid autonomous calls.
5. Build the integration engine first in read-only discovery/import mode, then add generation and sandbox execution.
6. Add dependencies only when a tested module requires them; avoid installing the full target stack prematurely.
7. Keep all work on an isolated feature branch until branch history and CI are verified. Do not merge to `main` automatically.

## 15. Architecture decision records required

Create individual ADRs before committing to:
- Temporal adoption versus extending the current durable queue;
- LiteLLM adapter versus native provider adapters;
- MCP SDK version and transport/security profile;
- PostgreSQL/pgvector search strategy;
- secrets backend selection and deployment mode;
- sandbox technology and outbound network policy;
- tenancy model and row-level security;
- connector signing, approval and revocation lifecycle.

## 16. Definition of a functioning organization

GeoLink is not considered an autonomous AI organization until an end-to-end acceptance scenario proves that it can:
1. accept an objective with constraints and a budget;
2. create a verifiable project plan;
3. assign scoped agents and select a suitable model;
4. discover or reuse a connector from trusted evidence;
5. request credentials/approval without exposing secrets;
6. execute a multi-step workflow with durable checkpoints;
7. recover from worker interruption without duplicate side effects;
8. reconcile actual usage and costs;
9. evaluate deliverables against acceptance criteria;
10. preserve decisions, evidence and artifacts for future projects.

---
This blueprint is the target architecture. Existing implementation status must be reported separately and verified against repository code and CI.
