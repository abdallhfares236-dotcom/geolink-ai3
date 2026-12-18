# Budgeted model execution adapter

`create_budgeted_model_task_handler` wraps the existing provider-policy model handler.
It is an opt-in composition layer; it does not alter default worker behavior.

## Paid execution sequence

1. Validate the task contract, require an explicit provider choice (never inherit an uninspected wrapped-handler default), and bind the task to the injected trusted approval.
2. Resolve the provider through `ProviderRegistry`; the task cannot grant itself approval.
3. Require a project scope and a trusted quote resolver result (amount in integer minor
   units, currency, and quote reference).
4. Atomically reserve against both project and task/run budgets.
5. Invoke the existing model handler.
6. Resolve actual settlement from a trusted application callback and settle the reservation.

The legacy floating-point `TaskRequest.budget` is not accepted as a price quote.
Local/mock execution bypasses monetary reservation. An OpenRouter `free_only` route
also bypasses monetary reservation, but only after a separate trusted
`allow_free_calls` approval, explicit `openrouter` allowlist entry, configured
credential, and explicit `:free` model ID are validated. This does not authorize
paid models or enable fallback to them.

## Ambiguous outcomes

An exception after dispatch may represent a billable request with a lost response.
The reservation is therefore retained and the adapter returns a non-retryable error.
Settlement callback or ledger failures after a successful provider response also retain
the reservation and are non-retryable. Operators must reconcile these reservations
against provider billing before releasing or settling them.

## Trust boundaries and limitations

Quote and settlement resolvers are trusted application dependencies; they must use a
verified pricing/billing source and must not read task metadata as authority. The
adapter is not wired into `build_default_service` by default. Deployment must opt in
with trusted callbacks and a configured ledger. SQLite remains single-host.


## Worker service integration

`build_default_service` accepts three optional trusted dependencies:
`budget_ledger`, `quote_resolver`, and `settlement_resolver`. Supply all three
together to enable budget enforcement for paid providers. Supplying only a subset
fails closed during service construction. The worker also requires the existing
deployment-injected trusted provider approval and explicit per-task provider choice.

The supplied ledger must already have project and run budget accounts configured
for each task. The quote resolver must return a verified `amount_minor`, ISO
currency code, and stable `quote_ref`; the settlement resolver must return the
verified `actual_minor` and `settlement_ref`. These callbacks are application
trust boundaries, not values accepted from the task request. No resolver or
price source is created automatically by the default service.

Without these dependencies, the default service retains its existing safe
behavior: mock/local execution works as configured, while paid execution still
requires trusted approval but does not gain budgeted-spend enforcement. Operators
must not enable paid production execution until verified quote and billing
resolvers and preconfigured budgets are supplied.
