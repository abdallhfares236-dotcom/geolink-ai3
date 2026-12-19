"""PostgreSQL snapshot backend for GeoLinkMemoryStore with optimistic concurrency."""
from __future__ import annotations
import json
from typing import Any
from sqlalchemy import create_engine,text
from sqlalchemy.engine import Engine
from github_self_evolver import GitHubSelfEvolver
from memory_store import (
    GeoLinkMemoryStore,ConcurrentMemoryUpdateError,MemoryStoreCorruptionError,
    _utc_now_iso,
)

class PostgreSQLGeoLinkMemoryStore(GeoLinkMemoryStore):
    """Multi-worker snapshot store preserving the existing GeoLinkMemoryStore API."""
    def __init__(self,database_url:str,*,evolver:GitHubSelfEvolver|None=None,
                 repo_path:str="state/platform_memory.json",engine:Engine|None=None):
        if not isinstance(database_url,str) or not database_url.strip():
            raise ValueError("PostgreSQL memory database URL is required")
        if not database_url.startswith(("postgresql://","postgresql+psycopg://","postgres://")):
            raise ValueError("PostgreSQLGeoLinkMemoryStore requires a PostgreSQL URL")
        # local_path explicitly selects the base class's JSON compatibility mode;
        # all actual reads/writes below are redirected to PostgreSQL.
        super().__init__(evolver=evolver or GitHubSelfEvolver(),
                         local_path="state/platform_memory.json",repo_path=repo_path)
        normalized=database_url.replace("postgres://","postgresql+psycopg://",1).replace("postgresql://","postgresql+psycopg://",1)
        self.engine=engine or create_engine(normalized,pool_pre_ping=True,future=True)
        with self.engine.begin() as conn:
            conn.execute(text("""CREATE TABLE IF NOT EXISTS geolink_memory_state(
                state_id SMALLINT PRIMARY KEY CHECK(state_id=1),
                version BIGINT NOT NULL,payload_json TEXT NOT NULL,updated_at VARCHAR(64) NOT NULL)"""))
            initial=self._default_state()
            conn.execute(text("""INSERT INTO geolink_memory_state(state_id,version,payload_json,updated_at)
                VALUES(1,0,:payload,:updated) ON CONFLICT(state_id) DO NOTHING"""),
                {"payload":json.dumps(initial,ensure_ascii=False,indent=2,allow_nan=False)+"\\n",
                 "updated":initial.get("updated_at",_utc_now_iso())})

    def _write_snapshot(self,state:dict[str,Any],*,force:bool=False)->int:
        normalized=self._normalize_state(state)
        expected=normalized.get("_storage_version",0)
        payload=dict(normalized);payload.pop("_storage_version",None)
        try:serialized=json.dumps(payload,ensure_ascii=False,indent=2,allow_nan=False)+"\n"
        except (TypeError,ValueError):raise ValueError("memory snapshot must contain finite JSON data") from None
        with self.engine.begin() as conn:
            lock_clause="" if self.engine.dialect.name=="sqlite" else " FOR UPDATE"
            row=conn.execute(text("SELECT version FROM geolink_memory_state WHERE state_id=1"+lock_clause)).mappings().first()
            current=int(row["version"]) if row else 0
            if not force and current!=expected:
                raise ConcurrentMemoryUpdateError(
                    f"Memory changed concurrently (expected version {expected}, found {current}); reload before retrying.")
            new_version=current+1
            conn.execute(text("""INSERT INTO geolink_memory_state(state_id,version,payload_json,updated_at)
                VALUES(1,:version,:payload,:updated)
                ON CONFLICT(state_id) DO UPDATE SET version=excluded.version,
                payload_json=excluded.payload_json,updated_at=excluded.updated_at"""),
                {"version":new_version,"payload":serialized,"updated":normalized.get("updated_at",_utc_now_iso())})
        return new_version

    def load(self,prefer_remote:bool=False)->dict[str,Any]:
        if prefer_remote and getattr(self.evolver,"is_configured",False):
            try:
                content,_=self.evolver.read_file(self.repo_path)
                if content.strip():
                    state=self._normalize_state(json.loads(content))
                    state["_storage_version"]=self._write_snapshot(state,force=True)
                    return state
            except Exception:
                # A remote outage may fall back to PostgreSQL; corruption in the
                # PostgreSQL snapshot itself is never treated as an empty store.
                pass
        with self.engine.begin() as conn:
            row=conn.execute(text("SELECT version,payload_json FROM geolink_memory_state WHERE state_id=1")).mappings().first()
        if row is None:
            state=self._default_state();state["_storage_version"]=0
            return state
        try:raw=json.loads(row["payload_json"])
        except (TypeError,json.JSONDecodeError) as exc:
            raise MemoryStoreCorruptionError("PostgreSQL memory snapshot is invalid; refusing to replace it with empty state.") from exc
        state=self._normalize_state(raw);state["_storage_version"]=int(row["version"])
        return state

    def save(self,state:dict[str,Any],sync_github:bool=False)->dict[str,Any]:
        normalized=self._normalize_state(state)
        normalized["updated_at"]=_utc_now_iso()
        normalized["_storage_version"]=self._write_snapshot(normalized)
        if isinstance(state,dict):
            state["_storage_version"]=normalized["_storage_version"]
            state["updated_at"]=normalized["updated_at"]
        if not sync_github or not getattr(self.evolver,"is_configured",False):
            return {"ok":True,"synced":False}
        remote=dict(normalized);remote.pop("_storage_version",None)
        serialized=json.dumps(remote,ensure_ascii=False,indent=2,allow_nan=False)+"\n"
        result=self.evolver.update_or_create_file(file_path=self.repo_path,new_content=serialized,
            commit_message="chore(memory): sync platform projects, hypotheses and run history")
        return {"ok":bool(result.get("ok")),"synced":bool(result.get("ok")),
                "commit_sha":result.get("commit_sha",""),"error":result.get("error","")}
