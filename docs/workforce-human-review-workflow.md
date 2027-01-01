# Human Workforce Review Workflow

The `workforce-approval.yml` workflow provides a manual review path for an exact proposal ID. It records `request_changes`, `reject`, `start_retraining`, and `retire` decisions. It also exposes `approve_staging` only after the independent staging verifier finds all four immutable evidence classes and confirms the exact successful main-branch staging run through the GitHub Actions API. Staging approval never activates a worker.

## Required repository configuration

- Secret: `GEOLINK_DATABASE_URL`, pointing to the same PostgreSQL database used by the executive proposal store and lifecycle log.
- Variable: `GEOLINK_WORKFORCE_APPROVER_ALLOWLIST`, a comma-separated list of GitHub usernames approved by a repository administrator.
- The workflow must be present on `main` and is restricted to manual dispatch on `main`.

The workflow derives identity from GitHub's runner context, checks the actor against the allowlist, binds the receipt to the proposal and action, and rejects reruns. For `approve_staging`, it additionally requires `ACTIONS_READ_TOKEN` and independently verifies the proposal-scoped evidence bundle. No actor field is accepted as workflow input.

## Safety

- This workflow records a review decision only; it does not activate or create executable workers.
- The selected action is audited in the PostgreSQL append-only lifecycle chain.
- No model calls, paid provider calls, deployment, credentials, or repository writes are performed.
- A missing database URL or empty allowlist fails closed.


Database prerequisite: apply `migrations/20261223_executive_management.sql` before enabling this workflow. The runtime does not create or alter executive or workforce audit tables; use a least-privilege application database role.

See [workforce-staging-evidence.md](workforce-staging-evidence.md) for the protected staging pipeline and database migration prerequisite.
