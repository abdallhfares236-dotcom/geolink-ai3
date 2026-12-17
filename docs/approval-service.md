# Durable approval service

`ApprovalStore` is a persistence primitive, not an authentication system. Its low-level
`decide` method trusts the caller to provide an authenticated identity and must not be
exposed directly to a user interface or an untrusted API route.

`AuthenticatedApprovalService` is the application-facing decision boundary. It resolves
the principal only by calling an injected deployment identity provider and requires:
- `authenticated is True`;
- a non-empty stable `subject`;
- the exact `admin` role from the trusted provider.

The service does not accept an identity, role, or authentication flag from UI input.
Without a configured provider, decisions fail closed with
`identity_provider_unavailable`. Listing pending requests remains read-only.

No identity provider is currently configured in the Streamlit deployment. Therefore,
approval decisions must remain disabled until a real authentication provider is
integrated and its session lifecycle, issuer, audience, signature, and role mapping
are verified. A Python callback is a trusted deployment boundary, not a substitute
for verifying an identity token.
