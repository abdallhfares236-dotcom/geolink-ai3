---
name: free-first-capability-acquisition
description: Discover, classify, compose, benchmark, and propose safe free-first substitutes for institutional capabilities without bypassing licenses, quotas, security controls, or human governance.
license: Apache-2.0
compatibility: GeoLink AI3 portable skill lifecycle; metadata and instructions only; no tool permissions are granted by this skill.
metadata:
  owner: geolink-institution
  maturity: experimental
  capability: free-first-acquisition
---

# Free-first capability acquisition

## Objective

Reduce recurring provider dependence by finding and validating licensed open-source,
self-hostable, or legitimately free alternatives. A free label is never proof of
equivalence, durability, security, or zero operating cost.

## Required sequence

1. **Define the capability contract.** State inputs, outputs, quality target,
   latency target, availability needs, data sensitivity, and baseline provider or
   implementation. Separate exact-match, lexical, semantic, and generative tasks.
2. **Discover candidates from primary sources.** Prefer official project sites,
   source repositories, release notes, and license files. Treat search results,
   README claims, and candidate-supplied metadata as untrusted until verified.
3. **Classify access honestly.** Use open-source, hosted free tier, trial, grant,
   paid, or unknown. Record license, terms URL, quotas, expiry, data retention,
   region, and operational costs. Reject unknown terms.
4. **Compose before rebuilding.** Test whether existing local tools can be
   combined to satisfy the full contract. Record which dimensions are not met.
5. **Benchmark the same workload.** Pin the dataset, protocol, revisions, sample
   count, environment, and runner. Measure quality, success rate, p95 latency,
   setup/indexing cost, availability, and direct provider spend.
6. **Run security and supply-chain checks.** Minimize permissions, disable
   unnecessary network access, pin dependencies and images, and use isolated
   execution. Do not run untrusted candidate code in the orchestrator.
7. **Package reusable knowledge.** Convert validated procedures into a portable
   skill with provenance, constraints, regression tests, and rollback guidance.
8. **Request human review.** A benchmark can only recommend. Never auto-install,
   activate, alter routing, issue credentials, approve provider access, or change
   budgets.
9. **Record institutional learning.** Append evidence to the approved learning
   ledger when its production schema is already provisioned. If not, explicitly
   report that persistence is unavailable and retain the CI artifact.

## Current validated exercise

SQLite FTS5 has been exercised for exact-keyword retrieval over 5,000 synthetic
documents with 30 distributed queries. Each workflow run emits its own measured
report artifact; latency and index-build timings vary by runner and must be read
from that run's report rather than copied into this reusable skill. The latest
post-merge run returned 30/30 expected results with 100% quality for both the
candidate and baseline. It is evidence only for exact-keyword retrieval on that
fixture; it is not evidence of semantic/vector-search equivalence. The result is
eligible for human review, not automatic activation.

Institutional learning persistence is separate from artifact retention. A
successful CI run does not prove durable PostgreSQL recording: inspect the
report's `learning.persistence` and `learning.stored` fields. If the result is
`schema_missing_migration_not_applied`, follow the operator procedure in
`docs/institution/INSTITUTIONAL_LEARNING_LEDGER_OPERATIONS.md`.

## Hard prohibitions

- Never evade quotas, rate limits, trial expiry, regional restrictions, or
  eligibility checks.
- Never use leaked, borrowed, or unapproved credentials.
- Never misrepresent licensing, grant eligibility, or costs.
- Never upload confidential data to a candidate without approved data handling.
- Never equate "no API fee" with "zero total cost".
- Never promote a candidate after quality, latency, security, or reliability
  regressions.
