# GeoLink AI Task Protocol (v1)

## Purpose

`ai_task_protocol.py` defines a provider-neutral data contract for work requests and
results. It is the boundary that future orchestration, model routing, and worker
adapters can share without depending on a specific model vendor.

## Contract

- `TaskRequest`: task/project identifiers, task type, objective, requested
  capabilities, optional preferred provider, optional bounded budget, timezone-aware
  deadline, idempotency key, and bounded metadata.
- `TaskResult`: task identifier, lifecycle status, summary, artifact references,
  provider label, mock-mode indicator, and a safe machine-readable error code.

Both types validate on construction and expose `to_dict()`. The
`validate_task_request()` and `validate_task_result()` helpers accept either a
validated object or a mapping.

## Validation and safety rules

- Provider labels are limited to the providers currently supported by
  `ModelGateway` plus explicit `mock` and `local` modes.
- Identifiers, task types, capabilities, text lengths, collection sizes, budget
  values, and deadline format/timezone are bounded and validated.
- NaN and infinity are rejected.
- Metadata must be JSON-compatible, at most 16 KiB, and no deeper than five
  nested levels. Credential-like metadata keys (API keys, tokens, passwords,
  secrets, credentials, authorization, and private keys) are rejected.
- Result envelopes carry artifact references rather than file contents or
  credentials. Failed results require a safe error code.
- The protocol performs no network calls, model invocation, queue writes, dynamic
  imports, or execution of task payloads.

## Integration boundary

This first version is intentionally a standalone contract. It does not replace
`ModelGateway`, the legacy `GeminiGateway`, `SQLiteTaskQueue`,
`WorkerDispatcher`, or `AgentTeamManager`, and it does not silently change their
existing interfaces.

The next integration step should add explicit adapters:
1. Orchestrator input -> `TaskRequest`.
2. Provider selection + `ModelGateway.generate()` -> normalized `TaskResult`.
3. Queue/worker job payloads -> validated request envelope.
4. Scheduler -> verified queue completion state before releasing dependent team steps.

The scheduler must inspect actual queue job states/results; it must never treat
caller-supplied or model-reported completion claims as proof that a dependency
finished successfully.

## Current limitations

- This module is a schema/validation boundary, not an autonomous agent runtime.
- It does not authenticate callers or authorize tools.
- Metadata key checks are a guardrail, not a general-purpose secret scanner.
- The SQLite queue remains single-host; this protocol does not make it distributed.
- Worker handlers remain trusted in-process Python callables, not a sandbox.
