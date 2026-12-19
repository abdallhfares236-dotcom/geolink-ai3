import json
import pytest
from sqlalchemy import create_engine, text
from postgres_tool_audit_store import PostgreSQLToolAuditStore
from tool_audit_backend_factory import create_tool_audit_store

def test_postgres_audit_store_persists_and_redacts_events_with_sqlite_compatible_engine():
    engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
    store=PostgreSQLToolAuditStore("postgresql://unused",engine=engine)
    event_id=store.record({"timestamp":123.5,"actor_role":"general","tool":"safe_echo",
        "status":"completed","details":{"argument_keys":["value"],"api_token":"secret","nested":{"password":"bad"}}})
    assert isinstance(event_id,str)
    event=store.list_events(10)[0]
    assert event["tool"]=="safe_echo"
    assert event["details"]["api_token"]=="[REDACTED]"
    assert event["details"]["nested"]["password"]=="[REDACTED]"
    engine.dispose()

def test_postgres_audit_store_rejects_invalid_or_oversized_event():
    engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
    store=PostgreSQLToolAuditStore("postgresql://unused",engine=engine)
    with pytest.raises(ValueError):
        store.record({"timestamp":float("nan"),"actor_role":"general","tool":"safe_echo","status":"ok"})
    with pytest.raises(ValueError,match="storage limit"):
        store.record({"timestamp":1,"actor_role":"general","tool":"safe_echo","status":"ok","details":{"data":"x"*17000}})
    engine.dispose()

def test_audit_factory_selects_postgres_or_sqlite(tmp_path,monkeypatch):
    import postgres_tool_audit_store
    class Fake:
        def __init__(self,url):self.url=url
    monkeypatch.setattr(postgres_tool_audit_store,"PostgreSQLToolAuditStore",Fake)
    store=create_tool_audit_store({"GEOLINK_DATABASE_URL":"postgresql+psycopg://db/x"})
    assert isinstance(store,Fake)
    local=create_tool_audit_store({"GEOLINK_AUDIT_DB_PATH":str(tmp_path/"audit.sqlite3")})
    assert local.__class__.__name__=="ToolAuditStore"

def test_audit_factory_fails_closed_for_explicit_postgres_without_url():
    with pytest.raises(RuntimeError,match="requires GEOLINK_DATABASE_URL"):
        create_tool_audit_store({"GEOLINK_AUDIT_BACKEND":"postgresql"})
