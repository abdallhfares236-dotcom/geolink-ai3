"""Select durable tool stores from the configured cloud database backend."""
from __future__ import annotations
import os
from typing import Any
from approval_store import ApprovalStore
from tool_audit_store import ToolAuditStore

def create_tool_stores_from_environment() -> tuple[Any, Any]:
    backend=os.getenv("GEOLINK_TOOL_STORES_BACKEND","auto").strip().lower()
    database_url=os.getenv("GEOLINK_DATABASE_URL","").strip()
    use_postgres=backend=="postgresql" or (backend=="auto" and database_url.startswith(("postgresql://","postgresql+")))
    if backend not in {"auto","sqlite","postgresql"}:
        raise ValueError("GEOLINK_TOOL_STORES_BACKEND must be auto, sqlite, or postgresql")
    if use_postgres:
        if not database_url.startswith(("postgresql://","postgresql+")):
            raise RuntimeError("PostgreSQL tool stores require GEOLINK_DATABASE_URL")
        from postgres_tool_stores import PostgresApprovalStore, PostgresToolAuditStore
        return PostgresApprovalStore(database_url),PostgresToolAuditStore(database_url)
    return (ApprovalStore(os.getenv("GEOLINK_APPROVAL_DB_PATH","workspace_data/tool_approvals.sqlite3")),
            ToolAuditStore(os.getenv("GEOLINK_TOOL_AUDIT_DB_PATH","workspace_data/tool_audit.sqlite3")))
