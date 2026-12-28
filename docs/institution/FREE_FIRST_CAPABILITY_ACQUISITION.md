# Free-first capability acquisition

GeoLink obtains capabilities in this order: reuse what is already available;
prefer a licensed, self-hostable open implementation; compose multiple free tools;
build the missing component; and consider paid access only after documenting a
capability gap and receiving task-scoped governance approval.

## Economic categories

- `open_source`: identifiable license and source are mandatory. Self-hosting may
  avoid provider fees, but compute, storage, bandwidth, and operations still cost.
- `free_tier`: hosted access governed by terms, quotas, rate limits, and policy
  changes. It is not open source or assumed permanently free.
- `trial`: temporary access with recorded expiry; never a durable substitute.
- `grant`: conditional credits or donated capacity with eligibility and expiry.
- `paid`: explicitly paid.
- `unknown`: rejected until terms are established.

## Executable live trial

`free_first_capability_cycle.py` executes a bounded real task: exact-keyword
retrieval over 30 distributed queries over 5,000 deterministic documents using SQLite FTS5, compared
with a Python in-memory scan on the same data. It records hit rate, quality,
latency, source, license, and decision. SQL values are parameterized; the trial
uses no network, paid provider, API key, or third-party package installation.

**Scope boundary:** this trial validates exact-keyword retrieval only. It is not
semantic search, vector search, embedding inference, or proof of equivalence to
those capabilities.

A candidate with a material query-latency regression (>20% versus the baseline) is rejected. A passing result is eligible only for human governance review. It cannot activate
a replacement, change model routing, grant credentials, or alter budgets.

## Institutional learning and recurrence

The cycle attempts to append its report to
`geolink_institutional_learning_cycles` only when PostgreSQL is configured and
the operator-applied migration has already created the table. Schema preflight is
read-only; the cycle never runs production DDL. Otherwise it clearly reports
non-durable persistence and uploads a 90-day workflow artifact.

GitHub Actions runs on manual dispatch and a daily schedule. This is a bounded
scheduled job, not a claim of an always-on worker.

## Operating rules

1. Discover candidates from primary project/provider sources.
2. Verify license or hosted terms, quotas, expiry, data handling, and provenance.
3. Review supply-chain and security risks.
4. Benchmark against a versioned baseline and the same task set.
5. Compose tools or build missing components where one candidate is insufficient.
6. Promote only after human review; retain rollback path and regression tests.
7. Record measured outcomes in the institutional learning ledger when its schema
   is already provisioned; otherwise state the persistence limitation.

Never evade quotas, rotate identities to bypass limits, use leaked credentials,
misrepresent grant eligibility, or violate licenses/terms.
\n\n## Automated candidate discovery\n\nThe scheduled/manual workflow also runs `free_first_capability_discovery.py`\nagainst GitHub's public repository search API for local inference, retrieval and\nmemory, workflow orchestration, and observability/evaluation. See\n`docs/institution/AUTOMATED_CAPABILITY_DISCOVERY.md` for security boundaries,\nsource limitations, and proposal review requirements. Discovery never installs\nor activates a result.\n