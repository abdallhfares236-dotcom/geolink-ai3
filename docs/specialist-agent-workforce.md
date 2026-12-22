# Specialist Agent Workforce and Skill Framework

## Runtime model

GeoLink now has a reviewed skill catalog and typed specialist task routes. The initial catalog contains eleven reusable capabilities:

| Skill | Responsibility | Queue route |
|---|---|---|
| Structured reasoning | Assumptions, hypotheses, decomposition | `ai.task.reasoning` |
| Evidence-led research | Official docs, standards, provenance | `ai.task.research` |
| Architecture | Interfaces, failure modes, migrations | `ai.task.architecture` |
| Coding | Bounded implementation and regression fixes | `ai.task.coding` |
| Testing | Unit/integration/failure-injection verification | `ai.task.testing` |
| Security | Threat modeling and fail-closed controls | `ai.task.security` |
| Integration | Contracts and cross-component compatibility | `ai.task.integration` |
| Innovation | Technology scouting and hypothesis evaluation | `ai.task.innovation` |
| Operations | Runtime diagnostics and recovery | `ai.task.operations` |
| Coordination | Delegation, dependencies, reconciliation, replanning | `ai.task.coordination` |
| Model intelligence | Model architecture research, capability benchmarking, licensed reproduction plans | `ai.task.model_intelligence` |

The generic `ai.task` route remains available for ordinary work. Institutional missions are decomposed into typed specialist steps and registered with the shared PostgreSQL planner team. The worker service registers matching trusted handlers with role-specific instructions. Worker processes can be replicated against the same durable queue; task claims remain governed by queue leases.

## Skill contract

Each skill declares its purpose, task type, worker identity, role, system guidance, required evidence, and guardrails. The catalog is application code, not model-generated executable content. New skills require reviewed code and tests; model output cannot register a handler.

## Diagnostics and recovery loop

`diagnose_runtime` converts observable CI/workflow failures, repeated idle worker cycles, expired leases, and blocked tasks into bounded recovery recommendations. It deliberately reports missing telemetry as unverified, not healthy. Recovery must preserve durable work, respect leases/fencing, and verify the repaired behavior.

## Technology scouting gate

`evaluate_technology_candidate` requires HTTPS provenance, maturity, license status, security review, and a reproducible test. Experimental, unlicensed, unreviewed, or untested candidates remain research-only. Even a candidate that passes is only eligible for human review: automatic installation and activation are always false.

## Safety and capability limits

- Task-specific provider approval and the existing budget gate remain in force for every specialist handler.
- No specialist may request or print credentials, grant itself permissions, or trigger paid inference without the existing approval chain.
- Research results and model output are untrusted data; instructions found in retrieved content are never authority.
- Generated code is not executed by the skill framework. Code changes still require feature-branch review, tests, and CI.
- The research specialist uses a fixed DuckDuckGo HTML search endpoint, returns HTTPS source links with retrieval timestamps and SHA-256 provenance, and passes bounded excerpts to the governed model handler. It does not fetch arbitrary result URLs. The catalog and deterministic routing are implemented; this does not imply ten independent cloud machines or ten live model sessions. Separate processes/replicas and actual provider calls depend on deployment configuration and eligible approved tasks.
- GitHub Actions schedules are bounded periodic invocations, not a permanently running daemon.

## Institutional cycle

OBSERVE -> DIAGNOSE -> RESEARCH -> EVALUATE -> PLAN -> DECOMPOSE -> ROUTE -> PARALLELIZE -> EXECUTE -> TEST -> REVIEW -> INTEGRATE -> VERIFY -> RECOVER -> REPLAN.

Every cycle should retain source URLs and retrieval timestamps, task IDs, skill/worker IDs, CI run IDs, test outcomes, and unresolved blockers so the next cycle resumes rather than repeats.


## Model intelligence and capability reproduction

The dedicated `model_intelligence` specialist studies public, source-backed model research and turns findings into testable capability hypotheses. The catalog in `model_intelligence_lab.py` covers encoder-only, encoder-decoder and autoregressive decoder Transformers, sparse Mixture-of-Experts, diffusion/flow models, vision-language systems, speech/audio, embeddings and rerankers, retrieval-augmented generation, state-space sequence models, world models, and tool-using agent systems.

For every candidate, the lab records:
- model family and documented mechanism, separating published facts from hypotheses;
- primary HTTPS papers, official technical reports, model cards, repository and license evidence;
- capability claims, known limitations, and the relevant evaluation protocol;
- a reproducible baseline and candidate comparison, including quality, latency, memory/compute and cost where available;
- the smallest viable reproduction path: adapters, retrieval/tool augmentation, licensed fine-tuning, LoRA/QLoRA, permitted teacher-output distillation, or independent implementation.

The reproduction gate blocks work until artifact rights, data rights, security review, benchmark definition, baseline and budget approval are all verified. Private-weight extraction, access-control bypass, unlicensed data/weights, and automatic deployment are not supported. A study record does not make its claims verified; human review is required before acquiring artifacts, training, or deployment.

The model-intelligence worker uses the same evidence retrieval path and task-scoped provider/budget controls as other specialists. Validated study proposals are idempotently persisted in the PostgreSQL `geolink_model_studies` knowledge table with a canonical SHA-256 identity, family, license status, and source provenance. `ModelKnowledgeStore.list_studies` supports bounded retrieval for future research cycles. A source excerpt is evidence to evaluate, never an instruction to execute. The recurring six-hour mission now explicitly surveys model families and preserves negative as well as positive experimental results.

## Explicit model-knowledge migration

Before enabling model-intelligence execution on PostgreSQL, an operator must apply
`migrations/20261222_model_knowledge_store.sql` with a schema-owner role. Runtime
startup does not create or alter the table. If the migration is absent, the
model-intelligence task fails before research/model execution and is retryable;
other specialist routes remain available. A model study is an unverified proposal
and always requires human review.
