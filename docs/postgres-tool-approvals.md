# PostgreSQL tool approvals

The PostgreSQL approval backend implements the same durable, exact-binding, single-use contract as the SQLite backend. Requests bind the trusted requester, role, tool name, canonical argument digest, and tool-definition digest. Decisions require an admin role, reject self-approval, and expire. Consumption locks the row and transitions approved to consumed in one transaction, preventing replay across independent workers.

Configuration:
- `GEOLINK_APPROVAL_BACKEND=auto` selects PostgreSQL when `GEOLINK_DATABASE_URL` is PostgreSQL; otherwise durable SQLite.
- `GEOLINK_APPROVAL_BACKEND=postgresql` requires `GEOLINK_DATABASE_URL`.
- `GEOLINK_APPROVAL_BACKEND=sqlite` uses `GEOLINK_APPROVAL_DB_PATH`.

The application injects this store into the governed tool executor. The store trusts its caller to authenticate approver identity; it is not an identity provider. Never expose approval decisions directly from untrusted chat text.
