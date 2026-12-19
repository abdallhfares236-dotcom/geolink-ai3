import os
import uuid
import pytest
from sqlalchemy import create_engine,text
from usage_ledger import UsageLedger,UsageLedgerError
from postgres_usage_ledger import PostgreSQLUsageLedger
from usage_ledger_backend_factory import create_usage_ledger

def test_postgres_usage_ledger_contract_on_sqlite_compatible_engine():
    engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
    ledger=PostgreSQLUsageLedger("postgresql://unused",engine=engine)
    first=ledger.record(event_id="event-1",provider="openai",model="gpt-test",task_id="task-1",
        input_tokens=10,output_tokens=5,is_mock=False)
    duplicate=ledger.record(event_id="event-1",provider="other",input_tokens=99,is_mock=True)
    assert first["input_tokens"]==10 and duplicate["input_tokens"]==10
    assert first["total_tokens"]==15 and first["estimated_cost"] is None
    assert first["is_mock"] is False
    summary=ledger.summary()
    assert summary["calls"]==1 and summary["live_calls"]==1 and summary["total_tokens"]==15
    engine.dispose()

def test_postgres_usage_ledger_validates_counts_latency_and_mock_calls():
    engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
    ledger=PostgreSQLUsageLedger("postgresql://unused",engine=engine)
    ledger.record(event_id="mock-1",provider="mock",is_mock=True,latency_ms=2.5)
    assert ledger.summary()["mock_calls"]==1
    with pytest.raises(UsageLedgerError):ledger.record(event_id="bad",provider="openai",input_tokens=-1)
    with pytest.raises(UsageLedgerError):ledger.record(event_id="bad-2",provider="openai",latency_ms=float("nan"))
    engine.dispose()

def test_usage_factory_selects_postgres_and_durable_sqlite(tmp_path,monkeypatch):
    import postgres_usage_ledger
    class Fake:
        def __init__(self,url):self.url=url
    monkeypatch.setattr(postgres_usage_ledger,"PostgreSQLUsageLedger",Fake)
    pg=create_usage_ledger({"GEOLINK_DATABASE_URL":"postgresql+psycopg://db/x"})
    assert isinstance(pg,Fake)
    local=create_usage_ledger({"GEOLINK_USAGE_DB_PATH":str(tmp_path/"usage.sqlite3")})
    assert isinstance(local,UsageLedger)

def test_usage_factory_fails_closed_for_missing_postgres_url():
    with pytest.raises(RuntimeError,match="requires GEOLINK_DATABASE_URL"):
        create_usage_ledger({"GEOLINK_USAGE_BACKEND":"postgresql"})

def test_postgres_usage_ledger_persists_idempotently_with_immutable_events():
    url=os.environ.get("GEOLINK_TEST_POSTGRES_URL")
    if not url:pytest.skip("PostgreSQL integration URL is not configured")
    ledger=PostgreSQLUsageLedger(url)
    marker="usage-"+uuid.uuid4().hex
    before=ledger.summary()
    event=ledger.record(event_id=marker,task_id=marker,provider="mock",model="mock-model",
        input_tokens=7,output_tokens=5,is_mock=True)
    duplicate=ledger.record(event_id=marker,provider="changed-provider",input_tokens=999,is_mock=False)
    after=ledger.summary()
    assert event["total_tokens"]==12 and event["estimated_cost"] is None and event["is_mock"] is True
    assert duplicate["provider"]=="mock" and duplicate["input_tokens"]==7
    assert after["calls"]==before["calls"]+1
    assert after["mock_calls"]==before["mock_calls"]+1
    with pytest.raises(Exception,match="append-only"):
        with ledger.engine.begin() as connection:
            connection.execute(text("UPDATE geolink_usage_events SET provider='tampered' WHERE event_id=:id"),{"id":marker})
    ledger.engine.dispose()
