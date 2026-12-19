"""Choose shared PostgreSQL or durable local SQLite human approval storage."""
from __future__ import annotations
import os
from typing import Any,Mapping
from approval_store import ApprovalStore

def create_approval_store(environ:Mapping[str,str]|None=None)->Any:
    env=os.environ if environ is None else environ
    backend=str(env.get("GEOLINK_APPROVAL_BACKEND","auto")).strip().lower()
    url=str(env.get("GEOLINK_DATABASE_URL","")).strip()
    if backend not in {"auto","sqlite","postgresql"}:
        raise ValueError("GEOLINK_APPROVAL_BACKEND must be auto, sqlite, or postgresql")
    use_pg=backend=="postgresql" or (backend=="auto" and url.startswith(("postgresql://","postgresql+","postgres://")))
    if use_pg:
        if not url.startswith(("postgresql://","postgresql+psycopg://","postgres://")):
            raise RuntimeError("PostgreSQL approval store requires GEOLINK_DATABASE_URL")
        from postgres_approval_store import PostgreSQLApprovalStore
        return PostgreSQLApprovalStore(url)
    path=str(env.get("GEOLINK_APPROVAL_DB_PATH","workspace_data/geolink_tool_approvals.sqlite3")).strip()
    if not path or path==":memory:":raise ValueError("GEOLINK_APPROVAL_DB_PATH must be a durable file path")
    return ApprovalStore(path)
