# Initial free-first capability candidate review — 2026-12-28

This is a source-based shortlist from the first automated discovery cycle plus
manual inspection of selected repositories' own README and LICENSE files. It is
not a deployment approval, compatibility test, security audit, or benchmark.
No candidate in this document has been installed or activated.

## Shortlist and disposition

| Candidate | Primary-source license evidence | Capability fit | Initial disposition |
|---|---|---|---|
| [Ollama](https://github.com/ollama/ollama) | [MIT LICENSE](https://github.com/ollama/ollama/blob/main/LICENSE) | Local model runner with REST API; model artifacts have their own licenses and hardware needs. | **Best first inference-runtime candidate** for a bounded compatibility test when a persistent compute host exists. Not executable on the user's phone-only setup as a production worker. |
| [Qdrant](https://github.com/qdrant/qdrant) | [Apache-2.0 LICENSE](https://github.com/qdrant/qdrant/blob/master/LICENSE) | Self-hosted vector database. | Candidate for a controlled vector-retrieval benchmark against the current PostgreSQL/pgvector path; do not add another database without measurable advantage. |
| [Milvus](https://github.com/milvus-io/milvus) | [Apache-2.0 LICENSE](https://github.com/milvus-io/milvus/blob/master/LICENSE) | Distributed vector database with standalone and lightweight modes. | Defer: likely more operational complexity than needed until measured scale justifies it. |
| [Conductor OSS](https://github.com/conductor-oss/conductor) | [Apache-2.0 LICENSE](https://github.com/conductor-oss/conductor/blob/main/LICENSE) | Durable workflow orchestration with persisted task progress. | Defer: overlaps the existing PostgreSQL queue, planner, worker lease, retry, and recovery work. Compare only if current durability gaps remain after the existing stack is proven. |
| [Sim](https://github.com/simstudioai/sim) | [Apache-2.0 LICENSE](https://github.com/simstudioai/sim/blob/main/LICENSE) | Self-hosted visual workflow and agent platform; its README lists Node.js 20+ and Docker for self-hosting. | Defer: broad UI/integration platform and likely duplicate orchestration surface, not a small drop-in component. |
| [MLflow](https://github.com/mlflow/mlflow) | [Apache-2.0 LICENSE.txt](https://github.com/mlflow/mlflow/blob/master/LICENSE.txt) | Self-hosted tracing, evaluation, monitoring, prompt management, and AI gateway. | Strong observability/evaluation candidate; first compare with the institution's current OpenTelemetry and evaluation evidence before introducing another service. |
| [Langfuse](https://github.com/langfuse/langfuse) | [Root LICENSE](https://github.com/langfuse/langfuse/blob/main/LICENSE) is MIT for core; [ee/LICENSE](https://github.com/langfuse/langfuse/blob/main/ee/LICENSE) separately governs enterprise directories. | Self-hosted LLM tracing and evaluation. | Conditional candidate: restrict review to MIT core; exclude EE directories unless a separate valid commercial entitlement is obtained. |
| [Open WebUI](https://github.com/open-webui/open-webui) | [Custom Open WebUI License](https://github.com/open-webui/open-webui/blob/main/LICENSE), not an SPDX/OSI license. It includes a branding-preservation condition and an end-user threshold/enterprise exception. | Self-hosted model interface. | Do not use as a white-label GeoLink front end without legal review and the required permissions; its UI overlap is also contrary to the single unified GeoLink surface. |
| [Pathway Serviette](https://github.com/pathwaycom/serviette) | [MIT LICENSE](https://github.com/pathwaycom/serviette/blob/main/LICENSE). | RAG server over selectable vector stores; README requires a free Pathway license key and documents optional hosted model API use. | Not a zero-dependency or automatically zero-cost substitute. Revisit only with a local embedder/model configuration and verified Pathway key terms. |

## Priority order

1. Keep the already-measured SQLite FTS5 path for exact-keyword retrieval; it
   does not replace semantic/vector retrieval.
2. Benchmark Qdrant against the existing PostgreSQL/pgvector design before
   adopting a separate vector service.
3. Evaluate Ollama only on a persistent host with sufficient CPU/RAM/GPU and
   separately licensed model weights; do not assume GitHub Actions runners or
   the user's phone provide durable inference capacity.
4. Compare MLflow and Langfuse core against existing OpenTelemetry traces and
   evaluation records; avoid duplicating telemetry systems.
5. Defer Conductor, Sim, and Milvus until a measured gap proves the current
   PostgreSQL worker architecture or retrieval design insufficient.

## Non-negotiable review gates

- Read the exact LICENSE file and any nested or third-party notices at the
  revision to be used. A repository-level license does not necessarily cover
  every subdirectory or bundled model.
- Verify hosted terms, quotas, retention, telemetry, and expiry separately;
  an open-source repository does not make hosted services free.
- Pin the commit/release and dependency graph; run vulnerability and
  supply-chain checks before executing candidate code.
- Benchmark the same workload and dataset against the current implementation,
  including p95 latency, quality, resource consumption, and setup/operations.
- Require a portable skill, regression tests, rollback instructions, and human
  governance approval before activation.

## Evidence boundary

The automated cycle searched four capability areas and returned 20 repository
proposals. It fetched eight license files through the canonical GitHub license
endpoint; six returned an identified SPDX license and two remained
unclassified. Manual inspection of the repositories linked above added
source-level details but does not turn any proposal into a production-approved
component. The report artifact is temporary evidence until the PostgreSQL
learning ledger is provisioned and an actual row is verified.
