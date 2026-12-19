# Budget ledger deployment selection

GeoLink's transactional budget ledger can use SQLite for a single-process development deployment or PostgreSQL for a shared multi-host worker fleet.

- `GEOLINK_BUDGET_LEDGER_BACKEND=auto` selects PostgreSQL when `GEOLINK_DATABASE_URL` is a PostgreSQL URL; otherwise it selects SQLite.
- `GEOLINK_BUDGET_LEDGER_BACKEND=postgresql` requires `GEOLINK_DATABASE_URL`.
- `GEOLINK_BUDGET_LEDGER_BACKEND=sqlite` uses `GEOLINK_BUDGET_DB_PATH`.

The factory does not create budgets or authorize providers. Project/run accounts, trusted provider approval, and verified price quotes remain required before any paid inference. The SQLite backend must use a durable file; in-memory storage is rejected.
