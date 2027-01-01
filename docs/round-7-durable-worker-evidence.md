# Round 7 — durable worker execution evidence

## Acceptance contract

The PostgreSQL cloud goal-to-worker acceptance run must prove more than a completed planner goal. For every expected step it now reads the durable task row by the nested TaskRequest identity and requires:

- task status is `completed`;
- a non-empty structured worker result is stored in PostgreSQL;
- at least one worker attempt is recorded;
- the completed row no longer retains lease owner or expiry fields.

The acceptance workflow uploads a 14-day artifact containing only bounded metadata (task ID, status, attempt count, result type, and boolean evidence flags), not task payloads or raw outputs.

## What this proves

The workflow runs a real `WorkerService` process against a disposable PostgreSQL 16 service with a mock-only provider. It proves durable queue intake, worker claim/execution, persisted result, lease release, planner advancement, and final goal completion for that CI run.

## What this does not prove

It does not prove production database migrations, a live external model provider, a permanently resident worker fleet, or 24/7 uptime. Those require separate production evidence and authorized operations.

## Institutional lesson

A completed goal is not sufficient evidence that every worker task completed correctly. Verify the task row, attempt count, durable result, and released lease independently. Keep the regression check in the same end-to-end acceptance workflow so the evidence is recreated on each tested commit.

## Cloud Pulse signal integrity

The hourly Cloud Pulse health report now returns a failing process exit code when any scheduled component is stale, missing, preflight-failed, or not executing. A green GitHub job therefore means the scheduled planner, worker (including its valid idle state), and executive supervisor meet their declared freshness and execution-state checks. This is a health signal for scheduled sessions, not a claim of permanent 24/7 residency.
