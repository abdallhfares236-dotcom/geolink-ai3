"""Select shared PostgreSQL or durable local SQLite usage storage."""
from __future__ import annotations
import os
from typing import Any,Mapping
from usage_ledger import UsageLedger

def create_usage_ledger(environ:Mapping[str,str]|None=None)->Any:
    env=os.environ if environ is None else environ
    backend=str(env.get("GEOLINK_USAGE_BACKEND","auto")).strip().lower()
    url=str(env.get("GEOLINK_DATABASE_URL","")).strip()
    if backend not in {"auto","sqlite","postgresql"}:
        raise ValueError("GEOLINK_USAGE_BACKEND must be auto, sqlite, or postgresql")
    use_pg=backend=="postgresql" or (
        backend=="auto" and url.startswith(("postgresql://","postgresql+","postgres://"))
    )
    if use_pg:
        if not url.startswith(("postgresql://","postgresql+psycopg://","postgres://")):
            raise RuntimeError("PostgreSQL usage ledger requires GEOLINK_DATABASE_URL")
        from postgres_usage_ledger import PostgreSQLUsageLedger
        return PostgreSQLUsageLedger(url)
    path=str(env.get("GEOLINK_USAGE_DB_PATH","workspace_data/geolink_usage.sqlite3")).strip()
    if not path or path==":memory:":
        raise ValueError("GEOLINK_USAGE_DB_PATH must be a durable file path")
    return UsageLedger(path)
