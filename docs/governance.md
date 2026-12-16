# GeoLink Governance Boundary

## Agent roles are not identities

The `role` string passed by an agent or caller is an authorization label,
not proof of who is calling. Unknown roles fail closed; they do not inherit
the `general` role's permissions. No role string by itself grants
`approve_sensitive`.

## Human approval

The legacy JSON approval list is a proposal/display queue only. A request
without an authenticated requester identity cannot be resolved. Decisions
require a deployment-supplied `approval_authorizer(identity, role)` callback,
an `admin` role, a different requester and approver, and a pending request.
A request cannot be decided twice.

The Streamlit interface currently displays pending requests but deliberately
does not expose approve/reject buttons because it has no configured identity
provider. A button click or the literal string `human_operator` is not
authentication. Do not configure the callback to trust caller-supplied role
strings or IDs.

For sensitive live tool execution, use the durable `ApprovalStore` workflow
documented in `docs/tool-runtime.md`. It binds the approval to the exact
arguments and tool definition and consumes it once. The deployment still
must authenticate the human approver before calling the store's decision API.

## Remaining integration work

The current legacy request list is not the authoritative live-tool approval
store. The UI and skill-promotion workflow must be migrated to the durable
store before enabling authenticated approval decisions end-to-end.
