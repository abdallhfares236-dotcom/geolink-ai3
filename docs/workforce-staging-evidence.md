# Independent workforce staging evidence

The protected-main workflow `.github/workflows/workforce-staging-evidence.yml` runs a bounded, provider-free evaluation for one exact proposal. Only proposal prefixes explicitly mapped in `workforce_worker_bindings.py` may bind to an existing trusted skill; proposal text and model output are never executable worker code.

It produces four independent evidence classes:

- **Evaluation:** workforce lifecycle, readiness-gate, skill registry, proposal-binding and PostgreSQL readiness-adapter tests.
- **Security:** dependency vulnerability audit and high-severity Bandit review of trusted worker/runtime code.
- **License:** installed dependency license metadata; unknown or empty license metadata fails closed.
- **Sandbox:** worker dispatcher, sandbox runtime, service and presence integration tests on an ephemeral GitHub-hosted runner.

The staging run persists immutable, proposal-scoped rows in `geolink_workforce_staging_evidence`. Each row binds the exact workflow run, main-branch commit, workflow path, evidence type, report digest and canonical payload hash. Update, delete and truncate are blocked by database triggers. The run also uploads the JUnit and audit reports plus a manifest whose hashes match the persisted rows.

After the source run has completed successfully, `.github/workflows/workforce-staging-evaluation-finalizer.yml` downloads that exact run's artifact. It independently verifies the completed main-branch run through the GitHub Actions API, recomputes report hashes against the append-only evidence rows, and records each passing candidate-relevant unit/integration test in `geolink_agent_evaluation_evidence` under a proposal-and-worker-code-fingerprint-scoped identity. Changes to the trusted worker runtime, approval path, staging workflow, migration or candidate test surface produce a different worker identity and require a fresh staging evaluation; unrelated documentation and operational-note changes do not. The finalizer requires at least eight verified test cases and a passing reliability threshold before marking the candidate eligible for human review. It does not approve or activate the worker.

The separate human approval workflow checks both the complete four-part staging bundle and the independent evaluation-ledger decision before an allowlisted reviewer can record `approve_staging` in the existing lifecycle hash chain. The decision is proposal-scoped and append-only.

## Runtime gate and activation boundary

A staged proposal is attached only to its code-reviewed built-in skill route. The worker dispatcher evaluates readiness after it claims a task but before it invokes the handler. The gate checks:

- the exact proposal's lifecycle state is `staging_approved`;
- at least eight independently verified, passing staging/evaluation records and the required Wilson lower confidence bound;
- a live host presence record advertising the exact specialist route;
- trusted worker registration and the existing PostgreSQL lease/fencing state; and
- a live approval for the exact task ID, provider and model.

If any check fails, the claim is safely released without running the handler or consuming an attempt. A staging decision does not grant provider permission, reserve budget, authorize paid calls, or execute a task by itself. The first real task still needs its own human-granted exact task-scoped provider approval. The generic worker route remains separate from proposal-bound specialist routes.

The scheduled worker keeps durable evaluation telemetry enabled and uses PostgreSQL exact-task approvals independently of the optional portable skill-context feature. The proposal-bound route is not registered unless durable evaluation, live presence and PostgreSQL approvals are all available.

## Database prerequisite

Apply the guarded executive/workforce schema migration after this change is merged. It verifies the staging evidence table, evaluation ledger table and immutable triggers, then grants the runtime role only the required SELECT/INSERT permissions (plus the existing narrowly scoped lifecycle permissions). The staging, finalizer and approval workflows fail closed if the schema, evidence bundle, database credentials or GitHub run verification is absent.

The staging migration is a separate guarded operator action; merging this code does not apply it automatically.
