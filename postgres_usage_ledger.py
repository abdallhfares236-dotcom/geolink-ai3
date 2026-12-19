"""Shared PostgreSQL token-usage ledger with the SQLite UsageLedger contract."""
from __future__ import annotations
from datetime import datetime,timezone
import math
from typing import Any
from sqlalchemy import create_engine,text
from sqlalchemy.engine import Engine
from usage_ledger import UsageLedgerError

class PostgreSQLUsageLedger:
    """Append-only, idempotent usage metadata; never stores prompts or guessed costs."""
    def __init__(self,database_url:str,*,engine:Engine|None=None):
        if not isinstance(database_url,str) or not database_url.strip():
            raise ValueError("PostgreSQL usage database URL is required")
        if not database_url.startswith(("postgresql://","postgresql+psycopg://","postgres://")):
            raise ValueError("PostgreSQLUsageLedger requires a PostgreSQL URL")
        normalized=database_url.replace("postgres://","postgresql+psycopg://",1).replace(
            "postgresql://","postgresql+psycopg://",1)
        self.engine=engine or create_engine(normalized,pool_pre_ping=True,future=True)
        with self.engine.begin() as conn:
            conn.execute(text("""CREATE TABLE IF NOT EXISTS geolink_usage_events (
                event_id VARCHAR(200) PRIMARY KEY,
                task_id VARCHAR(200),
                provider VARCHAR(80) NOT NULL,
                model VARCHAR(200),
                input_tokens BIGINT,
                output_tokens BIGINT,
                total_tokens BIGINT,
                latency_ms DOUBLE PRECISION,
                is_mock BOOLEAN NOT NULL,
                estimated_cost DOUBLE PRECISION,
                recorded_at VARCHAR(64) NOT NULL
            )"""))
            conn.execute(text("CREATE INDEX IF NOT EXISTS idx_usage_provider_time ON geolink_usage_events(provider,recorded_at)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS idx_usage_task ON geolink_usage_events(task_id)"))
            if self.engine.dialect.name=="postgresql":
                conn.execute(text("""CREATE OR REPLACE FUNCTION geolink_reject_usage_mutation()
                    RETURNS trigger LANGUAGE plpgsql AS $geolink$
                    BEGIN
                        RAISE EXCEPTION 'usage events are append-only';
                    END;
                    $geolink$"""))
                conn.execute(text("DROP TRIGGER IF EXISTS trg_geolink_usage_immutable ON geolink_usage_events"))
                conn.execute(text("""CREATE TRIGGER trg_geolink_usage_immutable
                    BEFORE UPDATE OR DELETE ON geolink_usage_events
                    FOR EACH ROW EXECUTE FUNCTION geolink_reject_usage_mutation()"""))

    @staticmethod
    def _optional_count(value:Any,field:str)->int|None:
        if value is None:return None
        if not isinstance(value,int) or isinstance(value,bool) or value<0:
            raise UsageLedgerError(f"{field} must be a non-negative integer or None")
        return value

    @staticmethod
    def _decode(row:Any)->dict[str,Any]:
        result=dict(row)
        result["is_mock"]=bool(result["is_mock"])
        return result

    def record(self,*,event_id:str,provider:str,model:str|None=None,task_id:str|None=None,
               input_tokens:int|None=None,output_tokens:int|None=None,total_tokens:int|None=None,
               latency_ms:float|None=None,is_mock:bool=False)->dict[str,Any]:
        if not isinstance(event_id,str) or not event_id.strip() or len(event_id)>200:
            raise UsageLedgerError("event_id must be a non-empty string up to 200 characters")
        if not isinstance(provider,str) or not provider.strip() or len(provider)>80:
            raise UsageLedgerError("provider must be a non-empty string up to 80 characters")
        for name,value in (("model",model),("task_id",task_id)):
            if value is not None and (not isinstance(value,str) or len(value)>200):
                raise UsageLedgerError(f"{name} must be a string up to 200 characters or None")
        if not isinstance(is_mock,bool):
            raise UsageLedgerError("is_mock must be a boolean")
        input_tokens=self._optional_count(input_tokens,"input_tokens")
        output_tokens=self._optional_count(output_tokens,"output_tokens")
        total_tokens=self._optional_count(total_tokens,"total_tokens")
        if latency_ms is not None and (
            isinstance(latency_ms,bool) or not isinstance(latency_ms,(int,float))
            or not math.isfinite(float(latency_ms)) or latency_ms<0
        ):
            raise UsageLedgerError("latency_ms must be a finite non-negative number or None")
        if total_tokens is None and input_tokens is not None and output_tokens is not None:
            total_tokens=input_tokens+output_tokens
        recorded_at=datetime.now(timezone.utc).isoformat()
        with self.engine.begin() as conn:
            conn.execute(text("""INSERT INTO geolink_usage_events
                (event_id,task_id,provider,model,input_tokens,output_tokens,total_tokens,
                 latency_ms,is_mock,estimated_cost,recorded_at)
                VALUES (:id,:task,:provider,:model,:input,:output,:total,:latency,:mock,NULL,:at)
                ON CONFLICT(event_id) DO NOTHING"""),
                {"id":event_id,"task":task_id,"provider":provider.strip(),"model":model,
                 "input":input_tokens,"output":output_tokens,"total":total_tokens,
                 "latency":float(latency_ms) if latency_ms is not None else None,
                 "mock":is_mock,"at":recorded_at})
            row=conn.execute(text("SELECT * FROM geolink_usage_events WHERE event_id=:id"),
                             {"id":event_id}).mappings().first()
        if row is None:raise UsageLedgerError("usage event could not be read after persistence")
        return self._decode(row)

    def summary(self)->dict[str,Any]:
        with self.engine.begin() as conn:
            row=conn.execute(text("""SELECT COUNT(*) AS calls,
                COALESCE(SUM(CASE WHEN is_mock=FALSE THEN 1 ELSE 0 END),0) AS live_calls,
                COALESCE(SUM(CASE WHEN is_mock=TRUE THEN 1 ELSE 0 END),0) AS mock_calls,
                SUM(input_tokens) AS input_tokens,SUM(output_tokens) AS output_tokens,
                SUM(total_tokens) AS total_tokens,SUM(estimated_cost) AS known_estimated_cost
                FROM geolink_usage_events""")).mappings().first()
        return dict(row or {})
