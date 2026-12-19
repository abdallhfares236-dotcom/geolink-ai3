"""PostgreSQL-backed durable stores for agent tool approvals and audit events."""
from __future__ import annotations
import json, math, time
from typing import Any, Mapping
from uuid import uuid4
from sqlalchemy import create_engine, text
from approval_store import _ID, _TOOL, _MAX_TTL_SECONDS, _canonical_digest, _safe_arguments_preview
from tool_audit_store import _MAX_DETAILS_BYTES, _TOOL_NAME, _redact

class PostgresApprovalStore:
    """PostgreSQL approval store with row-locked decisions and one-time consumption."""
    def __init__(self, database_url: str):
        if not isinstance(database_url, str) or not database_url.startswith(("postgresql://", "postgresql+")):
            raise ValueError("a PostgreSQL database URL is required")
        self.engine = create_engine(database_url, pool_pre_ping=True, future=True)
        with self.engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_tool_approvals (
                    request_id VARCHAR(36) PRIMARY KEY,
                    tool_name VARCHAR(64) NOT NULL, actor_role VARCHAR(64) NOT NULL,
                    requested_by VARCHAR(128) NOT NULL, arguments_digest CHAR(64) NOT NULL,
                    definition_digest CHAR(64) NOT NULL,
                    status VARCHAR(16) NOT NULL CHECK (status IN ('pending','approved','rejected','expired','consumed')),
                    requested_at DOUBLE PRECISION NOT NULL, expires_at DOUBLE PRECISION NOT NULL,
                    decided_by VARCHAR(128), decided_role VARCHAR(64), decided_at DOUBLE PRECISION,
                    decision_reason VARCHAR(500), consumed_at DOUBLE PRECISION,
                    arguments_preview_json TEXT NOT NULL DEFAULT '{}'
                )
            """))
            conn.execute(text("""ALTER TABLE geolink_tool_approvals
                ADD COLUMN IF NOT EXISTS arguments_preview_json TEXT NOT NULL DEFAULT '{}'"""))
            conn.execute(text("""CREATE INDEX IF NOT EXISTS idx_geolink_approvals_status_expiry
                                 ON geolink_tool_approvals(status, expires_at)"""))

    @staticmethod
    def definition_payload(definition: Any) -> dict[str, Any]:
        from approval_store import ApprovalStore
        return ApprovalStore.definition_payload(definition)

    def create_request(self, *, tool_name: str, actor_role: str, requested_by: str,
                       arguments: Mapping[str, Any], definition: Mapping[str, Any],
                       ttl_seconds: int = 900, now: float | None = None) -> dict[str, Any]:
        if not isinstance(tool_name, str) or not _TOOL.fullmatch(tool_name): raise ValueError("invalid tool name")
        if not isinstance(actor_role, str) or not actor_role.strip(): raise ValueError("actor_role is required")
        if not isinstance(requested_by, str) or not _ID.fullmatch(requested_by): raise ValueError("requested_by is invalid")
        if not isinstance(arguments, Mapping) or not isinstance(definition, Mapping): raise ValueError("arguments and definition must be objects")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 1 <= ttl_seconds <= _MAX_TTL_SECONDS: raise ValueError("ttl_seconds is invalid")
        timestamp = float(now if now is not None else time.time())
        if not math.isfinite(timestamp): raise ValueError("now must be finite")
        args_digest, definition_digest = _canonical_digest(dict(arguments)), _canonical_digest(dict(definition))
        request_id, expires_at = str(uuid4()), timestamp + ttl_seconds
        with self.engine.begin() as conn:
            conn.execute(text("""INSERT INTO geolink_tool_approvals
                (request_id,tool_name,actor_role,requested_by,arguments_digest,definition_digest,status,requested_at,expires_at,arguments_preview_json)
                VALUES (:id,:tool,:role,:requester,:args,:definition,'pending',:requested,:expires,:preview)"""),
                {"id":request_id,"tool":tool_name,"role":actor_role,"requester":requested_by,
                 "args":args_digest,"definition":definition_digest,"requested":timestamp,"expires":expires_at,
                 "preview":json.dumps(_safe_arguments_preview(arguments),ensure_ascii=False)})
        return {"request_id":request_id,"tool_name":tool_name,"actor_role":actor_role,"requested_by":requested_by,
                "status":"pending","requested_at":timestamp,"expires_at":expires_at,
                "arguments_digest":args_digest,"definition_digest":definition_digest}

    def decide(self, request_id: str, *, decision: str, decided_by: str,
               decided_role: str, reason: str = "", now: float | None = None) -> dict[str, Any]:
        if not isinstance(request_id,str) or not _ID.fullmatch(request_id): return {"ok":False,"status":"invalid"}
        if decision not in {"approve","reject"}: return {"ok":False,"status":"invalid"}
        if not isinstance(decided_by,str) or not _ID.fullmatch(decided_by): return {"ok":False,"status":"invalid"}
        if decided_role != "admin": return {"ok":False,"status":"denied"}
        if not isinstance(reason,str) or len(reason)>500: return {"ok":False,"status":"invalid"}
        timestamp=float(now if now is not None else time.time())
        if not math.isfinite(timestamp): return {"ok":False,"status":"invalid"}
        with self.engine.begin() as conn:
            row=conn.execute(text("SELECT * FROM geolink_tool_approvals WHERE request_id=:id FOR UPDATE"),
                             {"id":request_id}).mappings().first()
            if row is None: return {"ok":False,"status":"not_found"}
            if row["status"]!="pending": return {"ok":False,"status":row["status"]}
            if row["expires_at"]<=timestamp:
                conn.execute(text("UPDATE geolink_tool_approvals SET status='expired' WHERE request_id=:id AND status='pending'"),{"id":request_id})
                return {"ok":False,"status":"expired"}
            if row["requested_by"]==decided_by: return {"ok":False,"status":"self_approval_denied"}
            status="approved" if decision=="approve" else "rejected"
            conn.execute(text("""UPDATE geolink_tool_approvals SET status=:status,decided_by=:by,
                decided_role='admin',decided_at=:at,decision_reason=:reason
                WHERE request_id=:id AND status='pending'"""),
                {"status":status,"by":decided_by,"at":timestamp,"reason":reason,"id":request_id})
        return {"ok":True,"status":status,"request_id":request_id}

    def consume(self, request_id: str, *, tool_name: str, actor_role: str, actor_id: str,
                arguments: Mapping[str, Any], definition: Mapping[str, Any],
                now: float | None = None) -> dict[str, Any]:
        if not isinstance(request_id,str) or not _ID.fullmatch(request_id): return {"ok":False,"status":"invalid"}
        if not isinstance(actor_id,str) or not _ID.fullmatch(actor_id): return {"ok":False,"status":"invalid"}
        try: args_digest, definition_digest = _canonical_digest(dict(arguments)), _canonical_digest(dict(definition))
        except (TypeError,ValueError): return {"ok":False,"status":"invalid"}
        timestamp=float(now if now is not None else time.time())
        if not math.isfinite(timestamp): return {"ok":False,"status":"invalid"}
        with self.engine.begin() as conn:
            row=conn.execute(text("SELECT * FROM geolink_tool_approvals WHERE request_id=:id FOR UPDATE"),
                             {"id":request_id}).mappings().first()
            if row is None: return {"ok":False,"status":"not_found"}
            if row["status"] in {"pending","approved"} and row["expires_at"]<=timestamp:
                conn.execute(text("""UPDATE geolink_tool_approvals SET status='expired'
                    WHERE request_id=:id AND status IN ('pending','approved')"""),{"id":request_id})
                return {"ok":False,"status":"expired"}
            if row["status"]!="approved": return {"ok":False,"status":row["status"]}
            if (row["tool_name"]!=tool_name or row["actor_role"]!=actor_role or row["requested_by"]!=actor_id
                or row["arguments_digest"]!=args_digest or row["definition_digest"]!=definition_digest):
                return {"ok":False,"status":"binding_mismatch"}
            updated=conn.execute(text("""UPDATE geolink_tool_approvals SET status='consumed',consumed_at=:at
                WHERE request_id=:id AND status='approved' AND expires_at>:at"""),{"at":timestamp,"id":request_id})
            if updated.rowcount!=1: return {"ok":False,"status":"replayed"}
        return {"ok":True,"status":"consumed","request_id":request_id}

    def _find_matching_request(self, *, tool_name: str, actor_role: str, actor_id: str,
                               arguments: Mapping[str, Any], definition: Mapping[str, Any],
                               status: str, now: float | None = None) -> str | None:
        if status not in {"pending","approved"} or not isinstance(actor_id,str) or not _ID.fullmatch(actor_id): return None
        try: args_digest, definition_digest = _canonical_digest(dict(arguments)), _canonical_digest(dict(definition))
        except (TypeError,ValueError): return None
        timestamp=float(now if now is not None else time.time())
        if not math.isfinite(timestamp): return None
        with self.engine.connect() as conn:
            row=conn.execute(text("""SELECT request_id FROM geolink_tool_approvals
                WHERE tool_name=:tool AND actor_role=:role AND requested_by=:actor
                AND arguments_digest=:args AND definition_digest=:definition
                AND status=:status AND expires_at>:now ORDER BY requested_at ASC LIMIT 1"""),
                {"tool":tool_name,"role":actor_role,"actor":actor_id,"args":args_digest,
                 "definition":definition_digest,"status":status,"now":timestamp}).mappings().first()
        return str(row["request_id"]) if row else None

    def find_pending_request(self, **kwargs: Any) -> str | None:
        return self._find_matching_request(**kwargs,status="pending")
    def find_approved_request(self, **kwargs: Any) -> str | None:
        return self._find_matching_request(**kwargs,status="approved")

    def list_requests(self, *, status: str | None = None, limit: int = 50) -> list[dict[str,Any]]:
        allowed={"pending","approved","rejected","expired","consumed"}
        if status is not None and status not in allowed: raise ValueError("invalid status")
        if isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=500: raise ValueError("invalid limit")
        fields="request_id,tool_name,actor_role,requested_by,status,requested_at,expires_at,decided_by,decided_role,decided_at,decision_reason,consumed_at,arguments_preview_json"
        query=f"SELECT {fields} FROM geolink_tool_approvals"
        params={"limit":limit}
        if status is not None: query+=" WHERE status=:status"; params["status"]=status
        query+=" ORDER BY requested_at DESC LIMIT :limit"
        with self.engine.connect() as conn: rows=conn.execute(text(query),params).mappings().all()
        results=[]
        for row in rows:
            item=dict(row)
            item["arguments_preview"]=json.loads(item.pop("arguments_preview_json","{}") or "{}")
            results.append(item)
        return results

    def get_request(self, request_id: str) -> dict[str,Any] | None:
        with self.engine.connect() as conn:
            row=conn.execute(text("""SELECT request_id,tool_name,actor_role,requested_by,status,requested_at,
                expires_at,decided_by,decided_role,decided_at,decision_reason,consumed_at,arguments_preview_json
                FROM geolink_tool_approvals WHERE request_id=:id"""),{"id":request_id}).mappings().first()
        if not row: return None
        item=dict(row)
        item["arguments_preview"]=json.loads(item.pop("arguments_preview_json","{}") or "{}")
        return item


class PostgresToolAuditStore:
    """Append-only PostgreSQL audit events; raw arguments are never persisted."""
    def __init__(self, database_url: str):
        if not isinstance(database_url,str) or not database_url.startswith(("postgresql://","postgresql+")):
            raise ValueError("a PostgreSQL database URL is required")
        self.engine=create_engine(database_url,pool_pre_ping=True,future=True)
        with self.engine.begin() as conn:
            conn.execute(text("""CREATE TABLE IF NOT EXISTS geolink_tool_audit_events (
                event_id VARCHAR(36) PRIMARY KEY,timestamp DOUBLE PRECISION NOT NULL,
                actor_role VARCHAR(64) NOT NULL,tool VARCHAR(64) NOT NULL,
                status VARCHAR(64) NOT NULL,details_json TEXT NOT NULL)"""))
            conn.execute(text("""CREATE INDEX IF NOT EXISTS idx_tool_audit_timestamp
                ON geolink_tool_audit_events(timestamp)"""))

    def record(self,event:Mapping[str,Any])->str:
        if not isinstance(event,Mapping): raise TypeError("event must be a mapping")
        timestamp,role,tool,status,details=(event.get("timestamp"),event.get("actor_role"),
            event.get("tool"),event.get("status"),event.get("details",{}))
        if isinstance(timestamp,bool) or not isinstance(timestamp,(int,float)) or not math.isfinite(float(timestamp)):
            raise ValueError("event timestamp must be finite")
        if not isinstance(role,str) or not role or len(role)>64: raise ValueError("invalid actor role")
        if not isinstance(tool,str) or not _TOOL_NAME.fullmatch(tool): raise ValueError("invalid tool")
        if not isinstance(status,str) or not status or len(status)>64: raise ValueError("invalid status")
        if not isinstance(details,Mapping): raise ValueError("details must be an object")
        raw=json.dumps(details,ensure_ascii=False,allow_nan=False)
        if len(raw.encode("utf-8"))>_MAX_DETAILS_BYTES: raise ValueError("details too large")
        encoded=json.dumps(_redact(details),ensure_ascii=False,allow_nan=False)
        event_id=str(uuid4())
        with self.engine.begin() as conn:
            conn.execute(text("""INSERT INTO geolink_tool_audit_events
                (event_id,timestamp,actor_role,tool,status,details_json)
                VALUES (:id,:ts,:role,:tool,:status,:details)"""),
                {"id":event_id,"ts":float(timestamp),"role":role,"tool":tool,"status":status,"details":encoded})
        return event_id

    def list_events(self,limit:int=50)->list[dict[str,Any]]:
        if isinstance(limit,bool) or not isinstance(limit,int): raise ValueError("limit must be an integer")
        safe=max(1,min(limit,500))
        with self.engine.connect() as conn:
            rows=conn.execute(text("""SELECT timestamp,actor_role,tool,status,details_json
                FROM geolink_tool_audit_events ORDER BY timestamp DESC LIMIT :limit"""),{"limit":safe}).mappings().all()
        return [{"timestamp":r["timestamp"],"actor_role":r["actor_role"],"tool":r["tool"],
                 "status":r["status"],"details":json.loads(r["details_json"])} for r in rows]
