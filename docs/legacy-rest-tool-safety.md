# Legacy REST tool safety boundary

The legacy `call_rest_api` function is restricted to public, allowlisted,
read-only HTTPS GET requests.

- Exact host allowlist: `GEOLINK_ALLOWED_API_HOSTS`.
- HTTPS port 443 only.
- Resolve DNS once, reject every non-public answer, and pin the socket to a
  validated address while retaining TLS certificate and hostname verification.
- No redirects, request body, POST/PUT/PATCH/DELETE, Authorization/Cookie
  headers, custom credential headers, or credential-like query parameters.
- Only a small set of non-sensitive request headers is accepted.
- Request timeout is capped at 15 seconds and response size at 1 MiB.

Any API operation requiring credentials, a non-default port, a request body, or
a mutation must use the reviewed OpenAPI operation registry and governed
execution path. Mutating operations must pass durable approval.
