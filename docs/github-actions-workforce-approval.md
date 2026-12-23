# GitHub Actions Workforce Approval Identity

`github_actions_approval.py` provides a fail-closed approval verifier for the workforce lifecycle log.

## Trust boundary

The verifier accepts only a manual `workflow_dispatch` running from `refs/heads/main` in the exact configured repository and workflow, on its first attempt. The authenticated `GITHUB_ACTOR` must match `GITHUB_TRIGGERING_ACTOR` and be present in the administrator-managed `GEOLINK_WORKFORCE_APPROVER_ALLOWLIST` repository variable.

The receipt is bound to the proposal ID, lifecycle action, repository, workflow, actor, and run. Caller-supplied actor names are not trusted. Pushes, feature branches, reruns, unlisted actors, and mismatched receipts are rejected.

## Integration

Construct the verifier inside a trusted GitHub Actions job and inject it into `WorkforceLifecycleStore(engine, approval_verifier=verifier)`. Build receipts with `verifier.receipt_for(proposal_id, action)` from that same runner context.

This adapter authenticates the GitHub Actions dispatch context; it does not itself prove evaluation, security, license, or sandbox gates. `approve_staging` still requires those four independently established booleans, and still does not activate a worker. The workflow must check out reviewed code from `main`, keep the allowlist administrator-controlled, and never derive approval identity from task payloads or workflow inputs.


Database prerequisite: apply `migrations/20261223_executive_management.sql` before enabling this workflow. The runtime does not create or alter executive or workforce audit tables; use a least-privilege application database role.
