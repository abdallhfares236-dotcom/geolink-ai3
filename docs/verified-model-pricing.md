# Verified model pricing

GeoLink does not infer or scrape a model price during execution. Paid agent calls require a deployment-owned catalog entry containing the exact provider/model, integer minor-unit rates per million input/output tokens, official HTTPS source, verification timestamp, expiry, and verifier ID.

The checked-in `data/model_pricing.json` intentionally remains empty. This means no paid model is currently price-authorized. Adding a catalog entry is an administrative action and should be based on the provider's current official pricing page.

Quotes reserve a conservative upper bound using UTF-8 byte length plus per-message framing and the configured maximum output tokens. Actual settlement uses normalized provider token usage. If usage is missing or malformed, the full reservation is charged rather than treating the call as free. Reservations with ambiguous provider outcomes remain open for reconciliation.

Supported official source domains are restricted by provider in the code. Expired, future-dated, duplicate, malformed, or unofficial price entries fail closed.
