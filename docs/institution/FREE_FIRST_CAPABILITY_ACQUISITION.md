# Free-first capability acquisition

GeoLink should obtain a capability in this order: reuse what is already available;
prefer a licensed, self-hostable open implementation; compose multiple free tools;
build the missing component; and consider paid access only after documenting a
capability gap and receiving task-scoped governance approval.

## Economic categories (never conflate them)

- `open_source`: an identifiable license and source are mandatory. Self-hosting
  may avoid provider fees, but compute, storage, bandwidth, and operations still
  have costs.
- `free_tier`: hosted access governed by terms, quotas, rate limits, and possible
  policy changes. It is not open source and is not assumed to be permanently free.
- `trial`: temporary access with a recorded expiry; never a durable substitute.
- `grant`: conditional credits or donated capacity with eligibility and expiry.
- `paid`: explicitly paid.
- `unknown`: rejected until terms are established.

## Evaluation and promotion

`free_first_capability_acquisition.py` validates candidate metadata, produces a
capability acquisition plan, and evaluates candidate benchmark evidence against a
baseline. Promotion requires reproducible results, at least 30 samples, passing
acceptance tests, security review, and quality within the declared tolerance.
A passing candidate is only eligible for human governance review: this module
never installs code, activates tools, grants credentials, changes budgets, or
performs provider calls.

Benchmark records must preserve protocol ID, dataset version, sample count,
quality, latency, reproducibility, security result, and test result. Do not claim
equivalence from a single demo or from a provider's marketing description.

## Operating loop

1. Discover candidates from official project/provider sources.
2. Verify license or hosted terms, quotas, expiry, data handling, and provenance.
3. Review supply-chain and security risks.
4. Benchmark against the current capability baseline on a versioned dataset.
5. Compose tools or build missing components where one candidate is insufficient.
6. Promote only after human review; retain rollback path and regression tests.
7. Record measured outcomes in the institutional learning ledger when its
   PostgreSQL migration is applied; otherwise report that persistence is not active.

Never evade quotas, rotate identities to bypass limits, use leaked credentials,
misrepresent eligibility for grants, or violate licenses/terms. A free tier is
useful only within its published conditions.
