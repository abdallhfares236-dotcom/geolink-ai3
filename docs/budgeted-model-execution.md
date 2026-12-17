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
Local/mock execution bypasses monetary reservation.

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
