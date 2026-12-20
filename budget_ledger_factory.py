"""Select SQLite or shared PostgreSQL budget ledger from trusted deployment config."""
from __future__ import annotations
import os
from typing import Mapping,Any
from budget_ledger import BudgetLedger

def create_budget_ledger_from_environment(environ:Mapping[str,str]|None=None)->Any:
    env=os.environ if environ is None else environ
    backend=str(env.get("GEOLINK_BUDGET_LEDGER_BACKEND","auto")).strip().lower()
    database_url=str(env.get("GEOLINK_DATABASE_URL","")).strip()
    if backend not in {"auto","sqlite","postgresql"}:
        raise ValueError("GEOLINK_BUDGET_LEDGER_BACKEND must be auto, sqlite, or postgresql")
    use_postgres=backend=="postgresql" or (
        backend=="auto" and database_url.startswith(("postgresql://","postgresql+"))
    )
    if use_postgres:
        if not database_url.startswith(("postgresql://","postgresql+")):
            raise RuntimeError("PostgreSQL budget ledger requires GEOLINK_DATABASE_URL")
        from postgres_budget_ledger import PostgreSQLBudgetLedger
        return PostgreSQLBudgetLedger(database_url)
    path=str(env.get("GEOLINK_BUDGET_DB_PATH","workspace_data/geolink_budgets.sqlite3")).strip()
    if not path or path==":memory:":
        raise ValueError("GEOLINK_BUDGET_DB_PATH must be a durable file path")
    return BudgetLedger(path)
