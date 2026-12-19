import pytest
from sqlalchemy import create_engine
from memory_store import ConcurrentMemoryUpdateError
from postgres_memory_store import PostgreSQLGeoLinkMemoryStore
from memory_store_backend_factory import create_memory_store

def test_postgres_memory_store_load_save_and_domain_methods():
    engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
    store=PostgreSQLGeoLinkMemoryStore("postgresql://unused",engine=engine)
    state=store.load()
    assert state["_storage_version"]==0
    state["projects"].append({"project_id":"project-1","name":"GeoLink"})
    result=store.save(state)
    assert result["ok"] is True and state["_storage_version"]==1
    loaded=store.load()
    assert loaded["projects"][0]["project_id"]=="project-1"
    store.upsert_project({"project_id":"project-2","name":"Another project"})
    assert any(p.get("project_id")=="project-2" for p in store.load()["projects"])
    engine.dispose()

def test_postgres_memory_store_rejects_stale_concurrent_snapshot():
    engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
    first=PostgreSQLGeoLinkMemoryStore("postgresql://unused",engine=engine)
    second=PostgreSQLGeoLinkMemoryStore("postgresql://unused",engine=engine)
    stale=second.load()
    current=first.load();current["episodic_notes"].append({"note":"new"})
    first.save(current)
    stale["episodic_notes"].append({"note":"stale"})
    with pytest.raises(ConcurrentMemoryUpdateError):
        second.save(stale)
    engine.dispose()

def test_postgres_memory_store_fails_closed_on_corrupt_snapshot():
    engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
    store=PostgreSQLGeoLinkMemoryStore("postgresql://unused",engine=engine)
    with engine.begin() as conn:
        from sqlalchemy import text
        conn.execute(text("""INSERT INTO geolink_memory_state(state_id,version,payload_json,updated_at)
            VALUES(1,1,'{broken','now')"""))
    from memory_store import MemoryStoreCorruptionError
    with pytest.raises(MemoryStoreCorruptionError):
        store.load()
    engine.dispose()

def test_memory_factory_selects_postgres_or_sqlite(tmp_path,monkeypatch):
    import postgres_memory_store
    class Fake:
        def __init__(self,url,evolver=None):self.url=url
    monkeypatch.setattr(postgres_memory_store,"PostgreSQLGeoLinkMemoryStore",Fake)
    pg=create_memory_store({"GEOLINK_DATABASE_URL":"postgresql+psycopg://db/x"})
    assert isinstance(pg,Fake)
    local=create_memory_store({"GEOLINK_MEMORY_DB":str(tmp_path/"memory.sqlite3")})
    assert local.__class__.__name__=="GeoLinkMemoryStore"

def test_memory_factory_fails_closed_for_missing_postgres_url():
    with pytest.raises(RuntimeError,match="requires GEOLINK_DATABASE_URL"):
        create_memory_store({"GEOLINK_MEMORY_BACKEND":"postgresql"})
