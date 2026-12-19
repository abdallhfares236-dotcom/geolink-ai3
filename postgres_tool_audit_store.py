"""Shared PostgreSQL append-only tool audit store for cloud worker fleets."""
from __future__ import annotations
import json, math, re
from collections.abc import Mapping
from typing import Any
from uuid import uuid4
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

_SECRET_KEY=re.compile(r"(secret|token|password|api[_-]?key|authorization|cookie)",re.I)
_TOOL_NAME=re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")
_MAX_DETAILS_BYTES=16*1024

def _redact(value:Any,depth:int=0)->Any:
    if depth>5:return "[depth-limited]"
    if isinstance(value,Mapping):
        return {str(k):("[REDACTED]" if _SECRET_KEY.search(str(k)) else _redact(v,depth+1))
                for k,v in list(value.items())[:50]}
    if isinstance(value,(list,tuple)):return [_redact(v,depth+1) for v in value[:50]]
    if isinstance(value,str):return value[:500]
    if value is None or isinstance(value,(bool,int,float)):return value
    return "[unsupported]"

class PostgreSQLToolAuditStore:
    """Append-only event store; stores redacted metadata, never raw tool arguments."""
    def __init__(self,database_url:str,*,engine:Engine|None=None):
        if not isinstance(database_url,str) or not database_url.strip():
            raise ValueError("PostgreSQL audit database URL is required")
        if not database_url.startswith(("postgresql://","postgresql+psycopg://","postgres://")):
            raise ValueError("PostgreSQLToolAuditStore requires a PostgreSQL URL")
        normalized=database_url.replace("postgres://","postgresql+psycopg://",1).replace(
            "postgresql://","postgresql+psycopg://",1)
        self.engine=engine or create_engine(normalized,pool_pre_ping=True,future=True)
        with self.engine.begin() as conn:
            conn.execute(text("""CREATE TABLE IF NOT EXISTS geolink_tool_audit_events (
                event_id VARCHAR(36) PRIMARY KEY,
                timestamp DOUBLE PRECISION NOT NULL,
                actor_role VARCHAR(64) NOT NULL,
                tool VARCHAR(64) NOT NULL,
                status VARCHAR(64) NOT NULL,
                details_json TEXT NOT NULL)"""))
            conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tool_audit_timestamp ON geolink_tool_audit_events(timestamp)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS idx_tool_audit_tool ON geolink_tool_audit_events(tool,timestamp)"))
            if self.engine.dialect.name == "postgresql":
                conn.execute(text("""CREATE OR REPLACE FUNCTION geolink_reject_tool_audit_mutation()
                    RETURNS trigger LANGUAGE plpgsql AS $geolink$
                    BEGIN
                        RAISE EXCEPTION 'tool audit events are append-only';
                    END;
                    $geolink$"""))
                conn.execute(text("DROP TRIGGER IF EXISTS trg_geolink_tool_audit_immutable ON geolink_tool_audit_events"))
                conn.execute(text("""CREATE TRIGGER trg_geolink_tool_audit_immutable
                    BEFORE UPDATE OR DELETE ON geolink_tool_audit_events
                    FOR EACH ROW EXECUTE FUNCTION geolink_reject_tool_audit_mutation()"""))

    def record(self,event:Mapping[str,Any])->str:
        if not isinstance(event,Mapping):raise TypeError("event must be a mapping")
        timestamp=event.get("timestamp");role=event.get("actor_role")
        tool=event.get("tool");status=event.get("status");details=event.get("details",{})
        if isinstance(timestamp,bool) or not isinstance(timestamp,(int,float)) or not math.isfinite(float(timestamp)):
            raise ValueError("event timestamp must be finite")
        if not isinstance(role,str) or not role or len(role)>64:raise ValueError("event actor_role is invalid")
        if not isinstance(tool,str) or not _TOOL_NAME.fullmatch(tool):raise ValueError("event tool name is invalid")
        if not isinstance(status,str) or not status or len(status)>64:raise ValueError("event status is invalid")
        if not isinstance(details,Mapping):raise ValueError("event details must be a mapping")
        try:raw=json.dumps(details,ensure_ascii=False,allow_nan=False)
        except (TypeError,ValueError):raise ValueError("event details must be finite JSON data") from None
        if len(raw.encode("utf-8"))>_MAX_DETAILS_BYTES:raise ValueError("event details exceed the storage limit")
        clean=json.dumps(_redact(details),ensure_ascii=False,allow_nan=False)
        if len(clean.encode("utf-8"))>_MAX_DETAILS_BYTES:raise ValueError("event details exceed the storage limit")
        event_id=str(uuid4())
        with self.engine.begin() as conn:
            conn.execute(text("""INSERT INTO geolink_tool_audit_events
                (event_id,timestamp,actor_role,tool,status,details_json)
                VALUES (:id,:ts,:role,:tool,:status,:details)"""),
                {"id":event_id,"ts":float(timestamp),"role":role,"tool":tool,"status":status,"details":clean})
        return event_id

    def list_events(self,limit:int=50)->list[dict[str,Any]]:
        if isinstance(limit,bool) or not isinstance(limit,int):raise ValueError("limit must be an integer")
        safe=max(1,min(limit,500))
        with self.engine.begin() as conn:
            rows=conn.execute(text("""SELECT timestamp,actor_role,tool,status,details_json
                FROM geolink_tool_audit_events ORDER BY timestamp DESC,event_id DESC LIMIT :limit"""),
                {"limit":safe}).mappings().all()
        return [{"timestamp":r["timestamp"],"actor_role":r["actor_role"],"tool":r["tool"],
                 "status":r["status"],"details":json.loads(r["details_json"])} for r in rows]
