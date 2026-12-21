# Evidence-based agent evaluation

GeoLink separates pipeline simulation from demonstrated capability.

## Evidence classes

- `mock_simulation`: validates wiring and deterministic control flow. It is never counted as model or agent capability evidence, even when the simulated task returns success.
- `production_task`: a real task result. It contributes only when a trusted verifier sets `verified=true` and attaches an immutable evidence reference.
- `unit_test` / `integration_test`: test evidence tied to a CI run or test artifact.
- `human_review`: a human-verified evaluation record.

A model-generated statement that a task passed is not itself verification. The caller must attach an evidence reference and set verification only after checking the referenced result.

## Confidence calculation

The evaluator uses a Beta(2,2) prior:

`posterior_mean = (successes + 2) / (verified_samples + 4)`

It also calculates the 95% Wilson lower confidence bound:

`(p + z²/(2n) - z·sqrt(p(1-p)/n + z²/(4n²))) / (1 + z²/n)`

where `p = successes/n` and `z = 1.96`. Empty samples return zero.

## Promotion gate

An agent can become eligible for a human-reviewed upgrade proposal only when:
- at least 8 verified, non-mock evidence records exist;
- the 95% Wilson lower bound is at least 0.65;
- at least one verified unit or integration test exists;
- no verified test record is failing. Completed failed Baseline CI runs are retained as negative evidence after repository, exact SHA, run URL, and workflow identity are validated; pending or cancelled runs are not evidence.

Eligibility is not approval. The evaluation engine never auto-approves a change, marks tests as passed, edits agent code, or deploys a capability.

## Persistence and operational configuration

`PostgreSQLAgentEvaluationLedger` persists immutable evidence rows in PostgreSQL and blocks UPDATE, DELETE, and TRUNCATE through database triggers. Inserts are idempotent by record ID; conflicting replays are rejected. The active Streamlit app uses this store only when an operator explicitly configures `GEOLINK_AGENT_EVALUATION_DATABASE_URL`. Without that variable, the app uses the in-memory ledger. The PostgreSQL URL is server-side configuration and must never come from a task or model payload.

CI integration tests use the isolated `GEOLINK_TEST_POSTGRES_URL` service database and per-test schemas. Production deployments should use a dedicated least-privilege role and backups. A separate reviewer must still verify evidence before any promotion.

## Interoperability references

- [Agent Skills specification](https://agentskills.io/specification): portable, on-demand procedural capability packages. Skills package know-how; they do not replace runtime permission enforcement.
- [Model Context Protocol specification](https://modelcontextprotocol.io/specification/2025-11-25): standardized tool/resource connectivity.
- [Agent2Agent protocol](https://github.com/a2aproject/A2A/blob/main/docs/specification.md): agent-to-agent task delegation and interoperability.
- [OpenTelemetry GenAI semantic conventions](https://github.com/open-telemetry/semantic-conventions-genai): shared model, agent, tool, MCP, and A2A telemetry vocabulary. The conventions currently identify themselves as Development status, so GeoLink should pin a version and avoid assuming the GenAI attributes are stable.
