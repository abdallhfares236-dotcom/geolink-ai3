# Automated free-first capability discovery

## What runs

`free_first_capability_discovery.py` queries GitHub's public repository search
API across four fixed areas:

- local model inference runtimes;
- retrieval, vector storage, and memory;
- workflow orchestration and durable execution;
- observability and evaluation.

Each run is bounded to four requests and at most five results per area by
default. The optional GitHub Actions token is passed only as an authorization
header; it is never printed or written to the report. Pull-request runs do not
receive the token. The request host is fixed to `api.github.com`, timeouts and
response size are bounded, repository names are validated, and failures are
recorded without exposing exception messages or credentials.

## How to interpret results

Every result is a **proposal**, not a vetted capability. GitHub's repository
metadata may report an SPDX identifier, but the actual LICENSE, notices,
subdirectory carve-outs, dependencies, release provenance, security advisories,
deployment requirements, hosted terms, quotas, expiry, data handling, and
operating costs still require separate review. A missing or ambiguous license
is classified as `unknown`; it is never treated as free.

The discovery step does not clone, install, execute, activate, or route traffic
to any candidate. It does not grant credentials or change budgets. Candidate
promotion remains governed by the existing benchmark and human-approval gate.

## Output and limits

The JSON report includes source, query count, candidate metadata, failures,
and explicit limitations. It is uploaded with the existing 90-day capability
cycle artifact. GitHub search ranking is not an endorsement, and this process
is not an exhaustive scan of all open-source projects. A successful search
does not prove operational availability, compatibility, or security.

Primary API documentation:
https://docs.github.com/en/rest/search/search#search-repositories
