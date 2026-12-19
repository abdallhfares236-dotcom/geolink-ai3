"""Choose a shared PostgreSQL or durable local tool audit store."""
from __future__ import annotations
import os
from typing import Mapping,Any
from tool_audit_store import ToolAuditStore

def create_tool_audit_store(environ:Mapping[str,str]|None=None)->Any:
    env=os.environ if environ is None else environ
    backend=str(env.get("GEOLINK_AUDIT_BACKEND","auto")).strip().lower()
    url=str(env.get("GEOLINK_DATABASE_URL","")).strip()
    if backend not in {"auto","sqlite","postgresql"}:
        raise ValueError("GEOLINK_AUDIT_BACKEND must be auto, sqlite, or postgresql")
    use_pg=backend=="postgresql" or (backend=="auto" and url.startswith(("postgresql://","postgresql+","postgres://")))
    if use_pg:
        if not url.startswith(("postgresql://","postgresql+psycopg://","postgres://")):
            raise RuntimeError("PostgreSQL audit store requires GEOLINK_DATABASE_URL")
        from postgres_tool_audit_store import PostgreSQLToolAuditStore
        return PostgreSQLToolAuditStore(url)
    path=str(env.get("GEOLINK_AUDIT_DB_PATH","workspace_data/geolink_tool_audit.sqlite3")).strip()
    if not path or path==":memory:":raise ValueError("GEOLINK_AUDIT_DB_PATH must be a durable file path")
    return ToolAuditStore(path)
