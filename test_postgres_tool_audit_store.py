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


def test_postgres_audit_store_persists_concurrent_events_and_redacts_secrets():
    import os, time, uuid
    from concurrent.futures import ThreadPoolExecutor
    url=os.environ.get("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("PostgreSQL integration URL is not configured")
    store=PostgreSQLToolAuditStore(url)
    marker="audit-"+uuid.uuid4().hex
    def write(index):
        return store.record({"timestamp":time.time()+index/1000,
            "actor_role":"general","tool":"safe_echo","status":"completed",
            "details":{"run_marker":marker,"index":index,"api_token":"must-not-persist"}})
    with ThreadPoolExecutor(max_workers=6) as pool:
        event_ids=list(pool.map(write,range(12)))
    assert len(set(event_ids))==12
    events=store.list_events(limit=500)
    matching=[event for event in events if event["details"].get("run_marker")==marker]
    assert len(matching)==12
    assert {event["details"]["index"] for event in matching}==set(range(12))
    assert all(event["tool"]=="safe_echo" and event["actor_role"]=="general" and event["status"]=="completed" for event in matching)
    assert all(event["details"]["api_token"]=="[REDACTED]" for event in matching)
    from sqlalchemy import text
    with store.engine.begin() as connection:
        event_id=connection.execute(text("""SELECT event_id FROM geolink_tool_audit_events
            WHERE details_json::jsonb ->> 'run_marker'=:marker LIMIT 1"""),{"marker":marker}).scalar_one()
    with pytest.raises(Exception,match="append-only"):
        with store.engine.begin() as connection:
            connection.execute(text("UPDATE geolink_tool_audit_events SET status='tampered' WHERE event_id=:id"),
                               {"id":event_id})
