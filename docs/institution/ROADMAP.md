# Institutional Roadmap
Dates are intentionally omitted until scope, staffing, and resource assumptions are validated.

## P0 — Secure and observable foundation
- Establish repository and branch integrity and preserve a known-good baseline.
- Inventory modules, contracts, runtime configuration, and deployment.
- Define identity, permission, secret, audit, and approval boundaries.
- Establish capability maturity states and evidence requirements.
- Ensure CI validates the intended commit and branch.
- Threat-model tools, external handoffs, model calls, and autonomous changes.
Exit gate: repeatable CI, documented interfaces, no unresolved critical security issue, traceable capability claims.

## P1 — Durable institutional operations
- Complete task lifecycle: enqueue, claim, lease, heartbeat, cancellation, completion, retry, dead-letter, recovery.
- Enforce idempotency and fencing across workers.
- Establish durable project/task memory and safe schema migrations.
- Integrate budget reservations before paid model execution.
- Add telemetry and recovery/restore exercises.
Exit gate: concurrency and restart tests pass; stale workers cannot commit; budget and audit records reconcile.

## P2 — Agent and model platform
- Formalize agent manifests, tool scopes, lifecycle, and evaluation.
- Build model capability registry and benchmark-driven routing.
- Add fallback, quota, latency, cost, and provider health controls.
- Coordinate specialist teams with bounded parallelism and explicit ownership.
Exit gate: agent tasks are reproducible, scoped, measurable, and recoverable.

## P3 — Institutional knowledge and engineering
- Unify project, episodic, decision, skill, and research knowledge with provenance.
- Evaluate retrieval quality and retention.
- Mature isolated software execution, test generation, review, and release approval.
- Build an evidence registry.
Exit gate: traceable knowledge and verified engineering changes.

## P4 — Research and controlled evolution
- Establish experiment tracking, dataset lineage, reproducibility, and review.
- Add hypothesis evaluation and held-out benchmark sets.
- Run self-improvement experiments only in isolated branches/environments.
- Require human authorization for production promotion and sensitive actions.
Exit gate: measured improvement without regression, with rollback and audit evidence.

## P5 — Model laboratory and expansion
- Evaluate open model hosting and specialist fine-tuning economics.
- Build proprietary datasets only with rights, provenance, and privacy controls.
- Train or host models when benchmarks and total cost justify it.
- Expand products after reliability and customer value are demonstrated.
Exit gate: sustained quality/cost advantage in defined domains and viable resource model.

## Work selection
Rank work by strategic impact, dependency unlock, risk reduction, evidence strength, testability, cost, maintenance burden, reversibility, and opportunity cost. Safety, privacy, and authorization are hard constraints, not score bonuses.