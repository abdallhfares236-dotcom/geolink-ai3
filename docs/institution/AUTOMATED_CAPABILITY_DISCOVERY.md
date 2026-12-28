# Automated free-first capability discovery

## What runs

`free_first_capability_discovery.py` queries GitHub's public repository search
API across four fixed areas:

- local model inference runtimes;
- retrieval, vector storage, and memory;
- workflow orchestration and durable execution;
- observability and evaluation.

Each run performs four bounded repository searches (up to five results per area)
and verifies at most eight selected candidates through GitHub's canonical
repository license endpoint. Timeouts and response sizes are bounded. The optional GitHub Actions token is passed only as an authorization
header; it is never printed or written to the report. Pull-request runs do not
receive the token. The request host is fixed to `api.github.com`, timeouts and
response size are bounded, repository names are validated, and failures are
recorded without exposing exception messages or credentials.

## How to interpret results

Every result is a **proposal**, not a vetted capability. GitHub's repository
metadata may report an SPDX identifier, but the discovery client also fetches
the canonical repository license endpoint for a bounded subset and records a
SHA-256 digest of the returned license file. This confirms file content was
retrieved; it does not replace legal review of the LICENSE, notices,
subdirectory carve-outs, dependencies, release provenance, security advisories,
deployment requirements, hosted terms, quotas, expiry, data handling, and
operating costs still require separate review. A missing or ambiguous license
is classified as `unknown`; it is never treated as free.

The discovery step does not clone, install, execute, activate, or route traffic
to any candidate. It does not grant credentials or change budgets. Candidate
promotion remains governed by the existing benchmark and human-approval gate.

## Output and limits

The JSON report includes a unique cycle ID, source, query count, candidate metadata,
license-file digests, failures, learning-persistence status, and explicit
limitations. Trusted non-PR runs append the report to the existing institutional
learning ledger only when its table is already provisioned; pull-request runs
skip database persistence and never receive the database secret. The report is
also uploaded with the existing 90-day capability-cycle artifact. GitHub search ranking is not an endorsement, and this process
is not an exhaustive scan of all open-source projects. A successful search
does not prove operational availability, compatibility, or security.

Primary API documentation:
https://docs.github.com/en/rest/search/search#search-repositories


## Initial source-reviewed shortlist

See `docs/institution/FREE_FIRST_CANDIDATE_REVIEW_20261228.md` for the
first source-reviewed shortlist, including license carve-outs, fit against the
existing GeoLink architecture, and a ranked evaluation order. These are
proposals only; no software is approved for installation or activation.
