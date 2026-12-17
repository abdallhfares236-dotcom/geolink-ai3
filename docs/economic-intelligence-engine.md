# Economic Intelligence Engine — Phase 1

## Delivered foundation

- Versioned JSON catalog for model prices.
- Source-backed entries with provider, exact model identifier, currency,
  effective date, input/output rates per million tokens, HTTPS source URL,
  and explicit verification flag.
- Decimal-based input/output cost estimates.
- Fail-closed per-task budget preflight guard.

The initial catalog is intentionally empty. No provider prices are guessed
or copied from stale examples. A rate is usable only when marked verified
and its effective date applies to the estimate date.

## Safe use

Load the catalog with PriceCatalog.from_json("data/model_pricing.json").
Create a CostCalculator, then a BudgetGuard with a BudgetPolicy. Before a
model call, the trusted caller must provide conservative upper bounds for
input and output tokens and call BudgetGuard.authorize.

Unknown model prices fail closed. Estimates above the task ceiling are
rejected before the provider request is made.

## Current limitations

- This phase implements only a per-task preflight ceiling.
- It does not yet reserve budget across concurrent workers, enforce daily
  or project-wide limits, or reconcile actual charges after provider calls.
- Token ceilings must be supplied by a trusted caller; they are not inferred.
- The model task adapter continues to reject budgeted tasks until the guard
  is integrated with trusted token limits and reservation accounting.
- Taxes, currency conversion, cached-token tiers, batch discounts, and
  image/audio billing dimensions are not modeled.
- Catalog updates require human/source verification; no scraper can silently
  publish prices.

## Next integration gate

Add transactional budget reservations to shared accounting, reconcile usage
against provider-reported token counts, then wire the guard into the adapter.
Only after concurrency, retry, and crash-recovery tests pass should budgeted
live calls be enabled.
