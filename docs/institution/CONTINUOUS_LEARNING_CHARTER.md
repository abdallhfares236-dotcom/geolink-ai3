# Continuous Institutional Learning Charter

**Status:** proposed in PR; not active until the existing portable-skill approval and activation gates are completed.

## Permanent operating principle

Continuous learning is a standing requirement throughout GeoLink AI3's construction, operation, maintenance, and evolution. It is not a one-time onboarding task or an optional end-of-project phase.

For every engineering or operational work cycle, the responsible agents must run this loop:

`OBSERVE → ANALYZE → PLAN → EXECUTE → VERIFY → TEACH → EVALUATE → IMPROVE`

A cycle may produce a code change, test, documented lesson, skill candidate, runbook update, monitoring rule, or an evidence-backed decision not to change anything. Never manufacture a lesson when evidence is insufficient.

## Required per-cycle outputs

Before closing a work cycle, record:

1. **Work identity:** goal/task ID, repository and exact base/head SHA, responsible role, related PR/run IDs.
2. **Observed evidence:** relevant source paths, logs, test results, workflow states, and timestamps where available.
3. **Reasoning record:** hypotheses considered, evidence for/against them, root cause or explicit unresolved status.
4. **Action and safety boundary:** patch or decision, affected components, approvals required, and side effects deliberately avoided.
5. **Verification:** exact tests and CI runs, results, and any untested boundary.
6. **Transfer package:** concise lesson, reusable procedure, role-specific guidance, and a synthetic regression drill.
7. **Effectiveness result:** baseline and post-change measurements where feasible; otherwise mark measurement as pending.
8. **Follow-up:** remaining risk, owner role, next verification condition, and whether the lesson is only proposed or approved/active.

A cycle must not be marked taught merely because prose was written. The lesson must be discoverable by the intended role, pass the skill/package validators, and be exercised by a relevant drill or evaluation. If activation requires human approval, keep it quarantined until approval.

## Continuous learning cadence

- **Every task:** capture the lesson and determine which roles/components need it.
- **Every engineering round:** review lessons from the round, identify recurring failure patterns and update tests/runbooks/skill candidates.
- **Every milestone:** evaluate whether the new procedures measurably improve correctness, recovery, latency, or task completion without weakening safety.
- **After regressions/incidents:** perform a post-incident analysis, add a reproducible test, and verify the lesson prevents recurrence.
- **Periodically during operation:** sample older lessons, detect stale guidance, and revalidate it against current code and interfaces.

Do not invent background execution or scheduled cadence. A periodic review is operational only when its scheduler, execution record, and resulting evidence are observed.

## Role-to-role transfer

- Planner/orchestrator learns task decomposition, dependency ordering, acceptance criteria, and safe stop conditions.
- Researcher learns source provenance, hypothesis testing, and uncertainty handling.
- Coder learns minimal repairs, compatibility, secure coding, and readable diffs.
- Tester learns deterministic reproduction, boundary cases, fault injection, concurrency, and regression design.
- Security/governance learns threat modeling, least privilege, approvals, and audit evidence.
- Integration/release learns synchronization, conflict resolution, review discipline, exact-SHA CI, and rollback.
- Operations/recovery learns health signals, durable state, retry policy, lease ownership, fencing, and recovery verification.

Transfer means packaging a tested method for reuse, not blindly copying a model's answer. Agents must independently validate instructions against current repository state and policy.

## Effectiveness measurement

Track, where data exists:

- first-pass test success and regression escape rate;
- mean time to detect and diagnose;
- repair-to-verification time;
- recovery success and stale-worker rejection;
- task completion and rework rates;
- skill drill pass rate before/after a skill revision;
- policy violations, unauthorized side effects, and false completion claims (target: zero).

Compare like-for-like tasks and disclose sample size. Do not claim improvement from one anecdote or from a changed test suite alone. A lower failure count is not improvement if tests were removed or safety gates weakened.

## Skill lifecycle and governance

Lessons progress through explicit states:

`captured → drafted → validated → quarantined → approval_pending → approved → activated → evaluated → revised_or_retired`

Only the existing governed portable-skill lifecycle may move a skill into approval or activation. Digest-bind the exact reviewed content. Never auto-approve, auto-activate, grant tools, widen permissions, expose secrets, spend money, or alter production systems as a learning side effect. Revisions to an active skill require a new validation and approval cycle.

## Honest evidence labels

Use separate labels for `captured`, `validated`, `approved`, `activated`, and `effectiveness_verified`. A file in the repository is not proof that agents loaded it; a passing parser test is not proof of activation; activation is not proof of improved performance.

## Work-cycle record template

```yaml
work_cycle_id: "<durable-task-or-round-id>"
repository: "abdallhfares236-dotcom/geolink-ai3"
base_sha: "<exact-base-sha>"
head_sha: "<exact-head-sha-or-null>"
roles:
  - planner
  - researcher
  - coder
  - tester
  - security_governance
  - integration_release
  - operations_recovery
evidence:
  pull_requests: []
  workflow_runs: []
  tests: []
root_cause: "confirmed | unresolved | not_applicable"
lesson:
  state: "captured"
  summary: "<evidence-backed reusable lesson>"
  drill: "<test or scenario identifier>"
  affected_roles: []
effectiveness:
  baseline: null
  after: null
  sample_size: 0
  state: "pending"
safety:
  approvals_required: []
  production_side_effects: "none"
follow_up: []
```

This template is a contract for recording real work, not a claim that a durable learning ledger or scheduler is already running.
