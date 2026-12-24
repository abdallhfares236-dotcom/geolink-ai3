# Evidence-gated skill effectiveness evaluation

GeoLink separates three different claims:

1. **Observed execution telemetry** identifies where a worker may be struggling. It is not proof that a skill is defective.
2. **Paired benchmark evaluation** compares a baseline skill revision and a candidate revision on the exact same cases. It consumes supplied observations; it does not execute the benchmark or verify the external evidence references by itself.
3. **Human approval** is required before any skill revision is adopted. This evaluator never changes the registry, worker permissions, provider approvals, or runtime.

## Input contract

Each baseline and candidate observation contains:
- stable `case_id` present in both revisions;
- numeric score in the inclusive range 0..1;
- boolean pass/fail result;
- `verified=true`;
- an allowed evidence source (`production_task`, `unit_test`, `integration_test`, or `human_review`);
- a non-empty evidence reference.

Mock simulation and unverified records are rejected. Baseline and candidate skill fingerprints must be distinct SHA-256 digests, and their revision identifiers must differ.

## Conservative decision rule

The candidate is reported as improved only when:
- the configured minimum number of paired cases is present (default 8);
- the candidate's Wilson 95% lower confidence bound for decisive pair wins meets the configured floor (default 0.50);
- mean score delta meets the configured minimum (default +0.02);
- no baseline pass is turned into a candidate failure.

Ties do not count as wins. A score gain cannot hide a pass/fail regression. Insufficient sample size is reported separately from no measured improvement.

## Non-activation guarantee

The output always marks automatic promotion and skill mutation false and requires human review. The function evaluates supplied data only: it does not launch agents, call models, run benchmark cases, validate evidence URLs, or prove production performance. The evidence refs must be independently checked by the caller/reviewer before relying on the result.


## Durable PostgreSQL ledger

`PostgreSQLSkillEffectivenessStore` persists the complete advisory evaluation as canonical JSON, with a SHA-256 digest and idempotent evaluation ID. The database rejects updates, deletes, and truncation. The schema migration is `migrations/20261224_skill_effectiveness_evaluations.sql`.

The store refuses records that enable automatic promotion, skill mutation, worker-permission changes, benchmark execution claims, or omit human review. Persistence is not independent verification: the caller must validate evidence references and benchmark provenance. CI uses a temporary PostgreSQL service only; no production database is migrated by this change.
