# Unified-chat human tool approvals

Sensitive tool calls now have a complete request → review → exact retry lifecycle.

## Request and execution behavior

- Every persisted chat receives a stable internal actor ID (`geolink-agent-<chat-id>`). The model cannot choose or override it.
- When a tool requires approval, the agent creates one durable request bound to that chat actor, role, tool definition and canonical arguments.
- Repeated identical attempts reuse the pending request rather than flooding the approval queue.
- After an authenticated administrator approves the request, the next identical tool attempt discovers that approved request and passes its ID to the executor.
- The executor consumes the approval transactionally before invoking the handler. Changed arguments, changed tool definitions, another chat, expired approvals and replayed approvals do not authorize execution.
- Tools that do not require approval continue to run through the existing permission and audit path.

## Administrator setup

Configure these server-side environment variables (never in chat text):

- `GEOLINK_ADMIN_ID`: stable administrator subject identifier.
- `GEOLINK_ADMIN_TOKEN`: high-entropy secret of at least 32 characters.

The administrator opens **إعدادات المحادثة**, enters the token in the password field, and then uses:

- `/approvals` — list pending tool and skill requests.
- `/approve-tool <request-id>` — approve a pending tool request.
- `/reject-tool <request-id>` — reject a pending tool request.

The app compares the token using constant-time comparison, removes the submitted token from Streamlit session state, resolves the principal server-side, and expires the administrator session after 15 minutes. Logout clears the authenticated session immediately. The approval service still checks authenticated status, a non-empty administrator subject and the admin role. Missing configuration, failed authentication or a backend error fails closed. No token or administrator secret is generated, stored in this repository, or changed by this PR.

## Deployment precautions

This is a shared bearer-token administrator gate, not a replacement for a full OIDC/SSO identity provider. Deploy only behind HTTPS and a trusted access boundary, restrict access to the application, rotate the token if exposed, and do not share it with ordinary users. For multi-admin or public deployments, replace this gate with the organization's authenticated identity provider and per-user session binding.

Both SQLite and PostgreSQL stores support exact pending/approved lookup. PostgreSQL remains the recommended backend when app and workers run on multiple hosts.
