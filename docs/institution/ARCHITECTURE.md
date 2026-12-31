# Institutional Architecture and GeoLink Integration Map
Status: proposed mapping. Candidate module names are integration points, not proof of completed capability.

## Twelve layers and candidate integration points
| Layer | Responsibility | Candidate GeoLink surface | Validation needed |
|---|---|---|---|
| 1 Interfaces/products | User, operator, API experiences | Existing UI and API | Inventory endpoints and auth boundaries |
| 2 Identity/sessions | Users, service and agent identity | Existing auth/session mechanisms | Identity propagation and tenant isolation |
| 3 Cognitive runtime | Context and reasoning | agent_engine.py, model adapters | Separate policy from provider behavior |
| 4 Orchestration | Plans, delegation, teams | geolink_orchestrator.py, team scheduler | Cancellation, ownership, bounded concurrency |
| 5 Model gateway | Registry, routing, fallback, usage | model_gateway.py, provider registry, usage ledger | Capability declarations and benchmark routing |
| 6 Tools/connectors | Tool registry and external APIs | skill_registry.py, tool runtime, handoff adapters | Scopes, secrets, SSRF, prompt injection |
| 7 Execution | Durable tasks, workers, retries, leases | Queue, worker, planner and budget modules | Fencing, idempotency, dead-letter recovery |
| 8 Memory/knowledge | Project, episodic, decision and research memory | memory_store.py, SQLite/PostgreSQL stores | Migration, provenance, concurrency, retention |
| 9 Research/innovation | Experiments, hypotheses, datasets | Evolution and research modules | Reproducible experiment registry |
| 10 Evaluation/observability | Benchmarks, traces, evidence | CI, tests, usage ledger, metrics | Unified evaluation and evidence registry |
| 11 Governance/security | RBAC, approvals, audit, policy | governance.py and approval modules | Central identity and durable audit |
| 12 Infrastructure | Runtime, data, deployment, secrets | Existing deployment/runtime | Environment-specific operational validation |

## Twenty-system mapping
| # | System | Primary layers | Acceptance evidence |
|---:|---|---|---|
| 1 | Core systems engineering | 6,7,10 | Reproducible build/test and isolated execution |
| 2 | Foundation model science | 5,9,10,12 | Versioned benchmark and model card |
| 3 | Multimodal intelligence | 3,5,6 | Per-modality input/output tests |
| 4 | Reasoning and verification | 3,4,10 | Task-specific correctness benchmark |
| 5 | Planning and state models | 4,7,8 | Dependency-aware plans and recovery tests |
| 6 | Memory and knowledge | 8,10,11 | Retrieval, provenance, migration tests |
| 7 | Agent lifecycle | 3,4,11 | Permission, lifecycle, evaluation tests |
| 8 | Multi-agent coordination | 4,7,10 | Concurrency, cancellation, ownership tests |
| 9 | Tool integration | 6,11 | Scope, secret, connector contract tests |
| 10 | Long-running execution | 7,8,10,12 | Restart, retry, fencing, idempotency tests |
| 11 | Scientific discovery | 8,9,10 | Reproducibility and source provenance |
| 12 | Autonomous software engineering | 4,6,7,10,11 | Branch/PR workflow with approval and tests |
| 13 | Learning and adaptation | 8,9,10 | Held-out evaluation improvement |
| 14 | Governed self-improvement | 9,10,11 | Isolated experiment, review, rollback evidence |
| 15 | Evaluation and quality | 10,11 | Versioned benchmarks and release gates |
| 16 | Security and governance | 2,6,7,11 | Threat model and adversarial tests |
| 17 | Cloud and compute | 7,12 | SLO, restore, capacity evidence |
| 18 | Model training and serving | 5,9,12 | Dataset lineage, evaluations, rollback |
| 19 | Robotics | 3,6,7,11,12 | Simulation-first safety and hardware plan |
| 20 | AGI/future systems | 3,4,9,10,11 | Explicit hypotheses, benchmarks, safety review |

## Integration rules
1. Preserve existing public contracts unless a migration is approved.
2. Prefer adapters around current components over broad rewrites.
3. Keep domain contracts independent of model providers.
4. Workers must not commit results after losing a lease.
5. Paid model calls must pass budget policy before execution where required.
6. Enforce tool authorization at the execution boundary, not in prompts alone.
7. Capability states require commit-linked evidence.
8. Avoid premature microservice decomposition.

## Dependency direction
Interfaces call application services; application services use domain contracts; orchestration coordinates model, tool, memory, and execution ports; adapters implement external providers and persistence. Governance and evaluation cross-cut every layer. Adapters do not define institutional policy.

## Machine-checkable institutional crosswalk

The authoritative sector, system, and layer ownership is recorded in
`institution/architecture/systems.yaml`. The implementation inventory is
cross-checked against that catalog by `institutional_integration.py`; see
[the institutional integration contract](INTEGRATION_CONTRACT.md). A valid
crosswalk proves structural consistency only. It does not promote capability
maturity or establish production operation.
