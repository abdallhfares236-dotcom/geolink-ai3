"""Shared PostgreSQL single-use human approval records for cloud workers."""
from __future__ import annotations
import hashlib,json,math,re,time
from collections.abc import Mapping
from typing import Any
from uuid import uuid4
from sqlalchemy import create_engine,text
from sqlalchemy.engine import Engine

_ID=re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$")
_TOOL=re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")
_MAX_CANONICAL_BYTES=128*1024
_MAX_TTL_SECONDS=7*24*60*60
_FIELDS=("request_id,tool_name,actor_role,requested_by,status,requested_at,expires_at,"
         "decided_by,decided_role,decided_at,decision_reason,consumed_at")

def _digest(value:Any)->str:
    try:encoded=json.dumps(value,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(",",":")).encode()
    except (TypeError,ValueError):raise ValueError("approval data must be finite JSON-compatible data") from None
    if len(encoded)>_MAX_CANONICAL_BYTES:raise ValueError("approval data exceeds the configured size limit")
    return hashlib.sha256(encoded).hexdigest()

class PostgreSQLApprovalStore:
    """Transactional approvals bound to actor, exact tool contract and arguments."""
    def __init__(self,database_url:str,*,engine:Engine|None=None):
        if not isinstance(database_url,str) or not database_url.strip():raise ValueError("PostgreSQL approval database URL is required")
        if not database_url.startswith(("postgresql://","postgresql+psycopg://","postgres://")):
            raise ValueError("PostgreSQLApprovalStore requires a PostgreSQL URL")
        normalized=database_url.replace("postgres://","postgresql+psycopg://",1).replace("postgresql://","postgresql+psycopg://",1)
        self.engine=engine or create_engine(normalized,pool_pre_ping=True,future=True)
        with self.engine.begin() as conn:
            conn.execute(text("""CREATE TABLE IF NOT EXISTS geolink_tool_approvals(
                request_id VARCHAR(128) PRIMARY KEY,tool_name VARCHAR(64) NOT NULL,
                actor_role VARCHAR(64) NOT NULL,requested_by VARCHAR(128) NOT NULL,
                arguments_digest VARCHAR(64) NOT NULL,definition_digest VARCHAR(64) NOT NULL,
                status VARCHAR(16) NOT NULL,requested_at DOUBLE PRECISION NOT NULL,
                expires_at DOUBLE PRECISION NOT NULL,decided_by VARCHAR(128),
                decided_role VARCHAR(64),decided_at DOUBLE PRECISION,decision_reason VARCHAR(500),
                consumed_at DOUBLE PRECISION,
                CHECK(status IN ('pending','approved','rejected','expired','consumed')))"""))
            conn.execute(text("CREATE INDEX IF NOT EXISTS idx_geolink_approvals_status_expiry ON geolink_tool_approvals(status,expires_at)"))

    @staticmethod
    def definition_payload(definition:Any)->dict[str,Any]:
        schema=definition.input_schema
        def thaw(v):
            if isinstance(v,Mapping):return {str(k):thaw(x) for k,x in v.items()}
            if isinstance(v,(list,tuple)):return [thaw(x) for x in v]
            return v
        return {"name":definition.name,"description":definition.description,"permission":definition.permission,
                "requires_approval":definition.requires_approval,"idempotent":definition.idempotent,
                "input_schema":thaw(schema)}

    def create_request(self,*,tool_name:str,actor_role:str,requested_by:str,
                       arguments:Mapping[str,Any],definition:Mapping[str,Any],
                       ttl_seconds:int=900,now:float|None=None)->dict[str,Any]:
        if not isinstance(tool_name,str) or not _TOOL.fullmatch(tool_name):raise ValueError("invalid tool name")
        if not isinstance(actor_role,str) or not actor_role.strip():raise ValueError("actor_role is required")
        if not isinstance(requested_by,str) or not _ID.fullmatch(requested_by):raise ValueError("requested_by must be a trusted identity identifier")
        if not isinstance(arguments,Mapping) or not isinstance(definition,Mapping):raise ValueError("arguments and definition must be objects")
        if isinstance(ttl_seconds,bool) or not isinstance(ttl_seconds,int) or not 1<=ttl_seconds<=_MAX_TTL_SECONDS:
            raise ValueError("ttl_seconds must be between 1 second and 7 days")
        ts=float(now if now is not None else time.time())
        if not math.isfinite(ts):raise ValueError("now must be finite")
        ad,dd=_digest(dict(arguments)),_digest(dict(definition))
        rid=str(uuid4());expires=ts+ttl_seconds
        with self.engine.begin() as conn:
            conn.execute(text("""INSERT INTO geolink_tool_approvals
                (request_id,tool_name,actor_role,requested_by,arguments_digest,definition_digest,
                 status,requested_at,expires_at)
                VALUES (:id,:tool,:role,:actor,:ad,:dd,'pending',:ts,:expires)"""),
                {"id":rid,"tool":tool_name,"role":actor_role,"actor":requested_by,"ad":ad,"dd":dd,"ts":ts,"expires":expires})
        return {"request_id":rid,"tool_name":tool_name,"actor_role":actor_role,"requested_by":requested_by,
                "status":"pending","requested_at":ts,"expires_at":expires,"arguments_digest":ad,"definition_digest":dd}

    def decide(self,request_id:str,*,decision:str,decided_by:str,decided_role:str,
               reason:str="",now:float|None=None)->dict[str,Any]:
        if not isinstance(request_id,str) or not _ID.fullmatch(request_id):return {"ok":False,"status":"invalid"}
        if not isinstance(decision,str) or decision not in {"approve","reject"}:return {"ok":False,"status":"invalid"}
        if not isinstance(decided_by,str) or not _ID.fullmatch(decided_by):return {"ok":False,"status":"invalid"}
        if decided_role!="admin":return {"ok":False,"status":"denied"}
        if not isinstance(reason,str) or len(reason)>500:return {"ok":False,"status":"invalid"}
        ts=float(now if now is not None else time.time())
        if not math.isfinite(ts):return {"ok":False,"status":"invalid"}
        with self.engine.begin() as conn:
            lock_clause = "" if self.engine.dialect.name == "sqlite" else " FOR UPDATE"
            row=conn.execute(text("SELECT * FROM geolink_tool_approvals WHERE request_id=:id" + lock_clause),{"id":request_id}).mappings().first()
            if row is None:return {"ok":False,"status":"not_found"}
            if row["status"]!="pending":return {"ok":False,"status":row["status"]}
            if row["expires_at"]<=ts:
                conn.execute(text("UPDATE geolink_tool_approvals SET status='expired' WHERE request_id=:id AND status='pending'"),{"id":request_id})
                return {"ok":False,"status":"expired"}
            if row["requested_by"]==decided_by:return {"ok":False,"status":"self_approval_denied"}
            status="approved" if decision=="approve" else "rejected"
            conn.execute(text("""UPDATE geolink_tool_approvals SET status=:status,decided_by=:by,
                decided_role=:role,decided_at=:ts,decision_reason=:reason
                WHERE request_id=:id AND status='pending'"""),
                {"status":status,"by":decided_by,"role":decided_role,"ts":ts,"reason":reason,"id":request_id})
        return {"ok":True,"status":status,"request_id":request_id}

    def consume(self,request_id:str,*,tool_name:str,actor_role:str,actor_id:str,
                arguments:Mapping[str,Any],definition:Mapping[str,Any],now:float|None=None)->dict[str,Any]:
        if not isinstance(request_id,str) or not _ID.fullmatch(request_id):return {"ok":False,"status":"invalid"}
        if not isinstance(actor_id,str) or not _ID.fullmatch(actor_id):return {"ok":False,"status":"invalid"}
        try:ad,dd=_digest(dict(arguments)),_digest(dict(definition))
        except (TypeError,ValueError):return {"ok":False,"status":"invalid"}
        ts=float(now if now is not None else time.time())
        if not math.isfinite(ts):return {"ok":False,"status":"invalid"}
        with self.engine.begin() as conn:
            lock_clause = "" if self.engine.dialect.name == "sqlite" else " FOR UPDATE"
            row=conn.execute(text("SELECT * FROM geolink_tool_approvals WHERE request_id=:id" + lock_clause),{"id":request_id}).mappings().first()
            if row is None:return {"ok":False,"status":"not_found"}
            if row["status"] in {"pending","approved"} and row["expires_at"]<=ts:
                conn.execute(text("""UPDATE geolink_tool_approvals SET status='expired'
                    WHERE request_id=:id AND status IN ('pending','approved')"""),{"id":request_id})
                return {"ok":False,"status":"expired"}
            if row["status"]!="approved":return {"ok":False,"status":row["status"]}
            if (row["tool_name"]!=tool_name or row["actor_role"]!=actor_role or row["requested_by"]!=actor_id
                or row["arguments_digest"]!=ad or row["definition_digest"]!=dd):
                return {"ok":False,"status":"binding_mismatch"}
            updated=conn.execute(text("""UPDATE geolink_tool_approvals SET status='consumed',consumed_at=:ts
                WHERE request_id=:id AND status='approved' AND expires_at>:ts"""),{"ts":ts,"id":request_id})
            if updated.rowcount!=1:return {"ok":False,"status":"replayed"}
        return {"ok":True,"status":"consumed","request_id":request_id}

    def _find_matching_request(self,*,tool_name:str,actor_role:str,actor_id:str,
                               arguments:Mapping[str,Any],definition:Mapping[str,Any],
                               status:str,now:float|None=None)->str|None:
        if status not in {"pending","approved"} or not isinstance(actor_id,str) or not _ID.fullmatch(actor_id):
            return None
        try:ad,dd=_digest(dict(arguments)),_digest(dict(definition))
        except (TypeError,ValueError):return None
        ts=float(now if now is not None else time.time())
        if not math.isfinite(ts):return None
        with self.engine.connect() as conn:
            row=conn.execute(text("""SELECT request_id FROM geolink_tool_approvals
                WHERE tool_name=:tool AND actor_role=:role AND requested_by=:actor
                AND arguments_digest=:ad AND definition_digest=:dd
                AND status=:status AND expires_at>:now
                ORDER BY requested_at ASC LIMIT 1"""),
                {"tool":tool_name,"role":actor_role,"actor":actor_id,"ad":ad,"dd":dd,
                 "status":status,"now":ts}).mappings().first()
        return str(row["request_id"]) if row else None

    def find_pending_request(self,**kwargs:Any)->str|None:
        return self._find_matching_request(**kwargs,status="pending")

    def find_approved_request(self,**kwargs:Any)->str|None:
        return self._find_matching_request(**kwargs,status="approved")

    def list_requests(self,*,status:str|None=None,limit:int=50)->list[dict[str,Any]]:
        allowed={"pending","approved","rejected","expired","consumed"}
        if status is not None and status not in allowed:raise ValueError("invalid approval status")
        if isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=500:raise ValueError("limit must be between 1 and 500")
        query=f"SELECT {_FIELDS} FROM geolink_tool_approvals"
        params={"limit":limit}
        if status is not None:query+=" WHERE status=:status";params["status"]=status
        query+=" ORDER BY requested_at DESC LIMIT :limit"
        with self.engine.begin() as conn:rows=conn.execute(text(query),params).mappings().all()
        return [dict(r) for r in rows]

    def get_request(self,request_id:str)->dict[str,Any]|None:
        with self.engine.begin() as conn:
            row=conn.execute(text(f"SELECT {_FIELDS} FROM geolink_tool_approvals WHERE request_id=:id"),{"id":request_id}).mappings().first()
        return dict(row) if row is not None else None
