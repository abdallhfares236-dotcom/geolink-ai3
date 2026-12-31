# GeoLink Executive Management Kernel

## Database migration

The runtime does not create executive or workforce audit tables. Before enabling the supervisor or review workflow, apply `migrations/20261222_worker_presence.sql` and `migrations/20261223_executive_management.sql` with a schema-owner role. The application runtime should use a least-privilege role limited to the required SELECT/INSERT operations; the migration is a separate operator action.

## Purpose

The executive layer turns the operator's high-level directive into a managed institutional portfolio. It provides a reporting structure, domain directors, specialist routing, incident escalation, capability-gap intake, and reviewable workforce proposals.

## Organization

- **Chief executive:** receives the operator's goals and protects the institutional mission.
- **Chief of staff:** owns portfolio sequencing, dependencies, cadence, and the decision register.
- **Research director:** evidence gathering, model intelligence, standards, and technology scouting.
- **Engineering director:** architecture, implementation, API integration, and delivery.
- **Operations director:** durable storage, queues, runtime reliability, backups, and recovery.
- **Security and governance director:** identity, approvals, secrets boundaries, and audit.
- **Evaluation director:** tests, benchmarks, regression gates, and capability promotion.
- **Specialist workers:** bounded assignments reporting to the relevant director.

## Continuous management loop

1. Observe workflow, queue, storage, provider, worker, and research telemetry.
2. Diagnose a gap using evidence, not an invented assumption.
3. Rank gaps deterministically by impact (`critical`, `high`, `medium`, `low`) before applying the bounded portfolio capacity; stable gap IDs produce stable work IDs.
4. Assign a director and the narrowest available specialist.
5. Preserve explicit work dependencies as a validated acyclic DAG; independent work may proceed in parallel within policy limits.
6. Implement on a feature branch; test and record provenance.
7. Recover failed work with bounded retries and a rollback/containment plan.
8. Re-evaluate the result and carry unresolved blockers into the next cycle.
9. Propose a new logical employee or skill when the existing workforce cannot close the gap.
10. Require evaluation, security, license, and human review before a new executable worker is activated.

## Workforce lifecycle

A capability gap may create a **proposal** for a new logical specialist, with mission, required skills, evidence, and acceptance tests. A proposal is not an active worker. Existing agent skills can also receive evidence-gated evolution proposals: baseline and candidate metrics must have explicit higher/lower semantics, show a measurable improvement, and avoid regression. Proposals are stored in the PostgreSQL review register but are not automatically installed or activated. Generated code is never executed merely because a model proposed it. New executable handlers must pass sandboxing, tests, security and license review, task routing checks, and authenticated human approval.

## Authority boundaries

The operator directs goals and approves sensitive decisions. The executive kernel may plan and recommend bounded work. It does not:
- create or retrieve credentials;
- grant API/provider/tool permissions;
- bypass task-scoped approvals or budgets;
- spend money or enable paid inference;
- install unreviewed packages or execute untrusted generated code;
- deploy to production, merge pull requests, or write directly to main.

Storage growth means approved schema/object-store capacity planning, retention, quotas, backups, encryption, and restore verification—not unlimited uncontrolled storage. API connectivity means discovering documented interfaces, implementing authenticated and allowlisted adapters, and testing them; it does not bypass authentication, paywalls, rate limits, or access controls.

## Runtime reality

The kernel is a deterministic coordination and policy layer. The PostgreSQL cloud planner now writes an executive-cycle record during durable goal intake, before acknowledging the queue lease. ExecutiveManagementStore uses the same PostgreSQL engine as the task queue, is idempotent by goal/cycle ID, and rejects reuse of an ID with different content. Workforce proposals have a separate durable record API; proposal generation and activation remain distinct. Successful executive dispatch also writes an immutable receipt linking the cycle to its planner goal, so a queue submission is not represented only in ephemeral workflow output. A durable scheduler and PostgreSQL-backed runtime must invoke it for recurring cycles and persist cycle/decision records. A GitHub Actions schedule is periodic bounded execution, not a continuously running daemon. A successful plan submission does not prove a worker executed it; verify persisted task, worker, and result records independently.

## Controlled dispatch

`GEOLINK_ENABLE_EXECUTIVE_DISPATCH` is a separate opt-in, disabled by default. It is blocked unless `GEOLINK_ENABLE_CLOUD_PLANNER=true`. When both are enabled, the supervisor submits its bounded work items as an idempotent goal to the existing PostgreSQL continuous planner, routing each step through the trusted specialist registry. This stage only enqueues durable tasks: it does not make model calls, start worker processes, approve provider access, or authorize spending. Actual execution still depends on a separately running worker service and its task-scoped provider/budget approvals.

## Provider-approval backend and route ownership

The scheduled planner and executive dispatch share `GEOLINK_PROVIDER_APPROVAL_BACKEND` with the worker deployment. When `GEOLINK_ENABLE_FREE_MODEL_WORKER=true`, the workflow defaults this backend to `postgresql` unless an explicit repository variable overrides it. This selects the PostgreSQL task-scoped approval lookup/validation path; **it does not promote planner-created tasks or grant approvals**.

The planner always emits generic, unapproved `ai.task[.<specialist>]` routes, regardless of whether the backend is `none` or `postgresql`, and regardless of whether the free worker is enabled. Only the authenticated task-scoped approval-admin operation may persist an approval bound to one exact task ID/provider/model and then promote that queued task to `ai.task.approved.openrouter.*`. The worker claims only those approved routes. Generic tasks remain queued until explicitly approved; do not infer authorization from the backend setting or workflow configuration.

Keep the backend setting aligned across planner, supervisor, and worker so they use the same approval store. Alignment is not approval.

## Worker presence

The scheduled free-model worker verifies the worker-presence migration before claiming approved work and enables `GEOLINK_WORKER_PRESENCE_ENABLED=true` with a 30-second heartbeat and 90-second lease. A worker process reports online only while its session is alive; graceful exit marks it offline, and a crash is detected by lease expiry. An idle scheduled worker with an empty queue is not treated as an outage.
