# Budget reservation and settlement ledger

`BudgetLedger` provides transactional project/run budget accounting in integer minor
currency units. It does not estimate provider prices and does not call model providers.

## Required inputs

- An operator-configured budget account for each required project/run scope.
- A trusted quote reference and an explicit amount/currency before reservation.
- A verified settlement reference and actual amount after a billable operation.

No configured budget, quote, matching currency, or sufficient remaining capacity means
the reservation fails closed. A reservation is atomic across all supplied scopes.

## Lifecycle

- `reserve` moves the amount from available to reserved in every scope.
- `settle` releases the reserve and records actual spend. If actual exceeds the reserve,
  the ledger records `settled_overrun` and reports when the account is over budget;
  it does not pretend that a post-call overrun can be prevented retroactively.
- `release` is only for a caller that has established no billable side effect occurred.
  Ambiguous provider outcomes must remain reserved until reconciled.

Reservation and settlement calls are idempotent by stable IDs; conflicting replays fail.
Amounts are integer minor units to avoid floating-point rounding. Currency cannot change
after account creation, and budget limits cannot be reduced below reserved plus spent.

This ledger is a primitive, not yet wired into ModelGateway or worker dispatch. The
application must obtain quote/settlement references from trusted pricing/billing sources.
No provider price is inferred, and unknown costs must block paid execution. SQLite is
single-host; no distributed budget guarantee is claimed.
