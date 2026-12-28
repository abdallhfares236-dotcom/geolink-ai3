# Qdrant candidate evaluation

## Decision under test

Qdrant is a proposal, not an approved GeoLink dependency. The test runs the pinned `qdrant/qdrant:v1.21.0` image as an isolated loopback-only GitHub Actions container. It does not touch production services, use production data, install a Qdrant client into GeoLink, or route institutional traffic.

The architecture blueprint names PostgreSQL as the transactional source of truth and pgvector as a future option. At this test's start, the repository has no implemented pgvector adapter or matched PostgreSQL vector benchmark. Therefore exact in-process cosine search is a correctness/latency reference, **not evidence that Qdrant beats pgvector**.

## Reproducible workload

- 1,024 deterministic synthetic unit vectors, 64 dimensions.
- 32 deterministic noisy-neighbor queries, top-5.
- Four tenant partitions; every Qdrant query applies a tenant filter.
- Exact Python cosine ranking supplies Recall@5 ground truth.
- The workflow restarts Qdrant with its named volume retained and verifies collection/query persistence.
- Report includes index/upsert time, mean/min Recall@5, p50/p95 latency for Qdrant and exact Python search, and point counts.

## Acceptance gates

Unit tests pass; minimum Recall@5 is at least 0.95; no tenant-filter leakage; exactly 1,024 points survive restart; post-restart query returns five points.

A successful run proves only this pinned image can store/query this synthetic workload and persist it over a container restart. It does not establish semantic quality of an embedding model, production security, high availability, backup/restore, multi-node behavior, production cost, or superiority to pgvector.

## Governance and learning

- Activation remains false; no runtime dependency or production service is added.
- Record run URL, artifact digest, image tag, dataset ID, metrics, failures, and decision in the institutional learning ledger after its approved migration is applied.
- Compare with pgvector only after a real PostgreSQL vector extension/adapter and matched workload exist.
- Preserve negative results; do not retry without a changed hypothesis.
- Human approval is required before deployment or adoption.


## First measured result — 2026-12-28

- Workflow run: [#52378763230](https://github.com/abdallhfares236-dotcom/geolink-ai3/actions/runs/52378763230)
- Artifact: `geolink-qdrant-candidate-52378763230`
- Artifact SHA-256: `cb2d209cc5976747db2cc424b343b301ace93feefe06cf5fd7b87f54f78bb3c4`
- Exact tested image: `qdrant/qdrant:v1.21.0`; the corresponding source tag's root LICENSE declares Apache-2.0: https://github.com/qdrant/qdrant/blob/v1.21.0/LICENSE
- Unit tests, container startup, workload, tenant filter checks, restart, and persistence verification all passed.
- Recall@5 mean/min: **1.000 / 1.000** across 32 queries.
- 1,024 points persisted before and after container restart; post-restart query passed.
- Index + upsert: **329.237 ms**.
- Qdrant REST query p50/p95: **1.501 / 2.2332 ms**.
- Exact Python cosine p50/p95: **1.133 / 1.7785 ms**.
- Resource snapshot after workload: **26.19 MiB RAM**, **0.04% CPU** at the sampling instant.

### Institutional lesson and disposition

The candidate passes a bounded functional, tenant-filter, and restart-persistence smoke benchmark. On this small synthetic workload its REST p95 is about 1.26x the exact in-process Python baseline, so the test provides **no performance case for adopting a separate vector service**. This is not a pgvector comparison and does not measure semantic embedding quality. Keep Qdrant **deferred / not activated** until a matched pgvector benchmark demonstrates a material benefit at a realistic scale.

The run's institutional ledger write is still blocked: the trusted free-first cycle reported `schema_missing_migration_not_applied` and `stored=false`. This committed evaluation note plus the 90-day Actions artifact preserve the evidence for now; they do not substitute for the pending approved ledger migration.
