# Human Workforce Review Workflow

The `workforce-approval.yml` workflow provides a manual review path for an exact proposal ID. It records only `request_changes`, `reject`, `start_retraining`, and `retire` decisions. It deliberately does not expose `approve_staging` until independently verifiable evaluation, security, license, and sandbox evidence is persisted and connected to the lifecycle gate.

## Required repository configuration

- Secret: `GEOLINK_DATABASE_URL`, pointing to the same PostgreSQL database used by the executive proposal store and lifecycle log.
- Variable: `GEOLINK_WORKFORCE_APPROVER_ALLOWLIST`, a comma-separated list of GitHub usernames approved by a repository administrator.
- The workflow must be present on `main` and is restricted to manual dispatch on `main`.

The workflow derives identity from GitHub's runner context, checks the actor against the allowlist, binds the receipt to the proposal and action, and rejects reruns. No actor field is accepted as workflow input.

## Safety

- This workflow records a review decision only; it does not activate or create executable workers.
- The selected action is audited in the PostgreSQL append-only lifecycle chain.
- No model calls, paid provider calls, deployment, credentials, or repository writes are performed.
- A missing database URL or empty allowlist fails closed.


Database prerequisite: apply `migrations/20261223_executive_management.sql` before enabling this workflow. The runtime does not create or alter executive or workforce audit tables; use a least-privilege application database role.
