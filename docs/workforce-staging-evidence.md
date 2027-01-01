# Independent workforce staging evidence

The protected-main workflow `.github/workflows/workforce-staging-evidence.yml` runs a bounded, provider-free evaluation for one exact proposal. It produces four independent evidence classes:

- **Evaluation:** workforce lifecycle, readiness-gate and PostgreSQL adapter tests.
- **Security:** dependency vulnerability audit and high-severity Bandit review of trusted worker/runtime code.
- **License:** installed dependency license metadata; unknown or empty license metadata fails closed.
- **Sandbox:** worker dispatcher, sandbox runtime, service and presence integration tests on an ephemeral GitHub-hosted runner.

The workflow persists immutable, proposal-scoped rows in `geolink_workforce_staging_evidence`. Each row binds the exact workflow run, main-branch commit, workflow path, evidence type, report digest and canonical payload hash. Update, delete and truncate are blocked by database triggers.

A later, separate human approval workflow checks the complete four-part bundle, recomputes the hashes, and independently queries the GitHub Actions API to verify that the exact staging run completed successfully on main with no rerun. Only then can the authenticated allowlisted reviewer record `approve_staging` in the existing lifecycle hash chain.

Staging evidence is not production execution evidence and does not activate a worker, grant provider approval, reserve budget, or authorize paid calls. The runtime readiness gate remains a separate check of verified non-mock evaluation history, live worker presence, lifecycle-chain validity, trusted routing and exact task-scoped provider approval.

## Database prerequisite

Apply `migrations/20270102_workforce_staging_evidence.sql` through the guarded schema-owner migration workflow after this change is merged. The migration workflow verifies the table and immutable triggers and grants the runtime role only SELECT/INSERT. The staging and approval workflows fail closed if the table or required credentials are absent.
