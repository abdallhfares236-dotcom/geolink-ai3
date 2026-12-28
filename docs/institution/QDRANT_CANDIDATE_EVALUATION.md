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
