import pytest
from sqlalchemy import create_engine
from postgres_usage_ledger import PostgreSQLUsageLedger,UsageLedgerError
from usage_ledger_backend_factory import create_usage_ledger

def test_postgres_usage_ledger_is_idempotent_and_never_invents_cost():
    engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
    ledger=PostgreSQLUsageLedger("postgresql://unused",engine=engine)
    first=ledger.record(event_id="event-1",provider="openai",model="gpt-test",task_id="task-1",
        input_tokens=10,output_tokens=5,is_mock=False)
    duplicate=ledger.record(event_id="event-1",provider="openai",model="gpt-test",task_id="task-1",
        input_tokens=99,output_tokens=99,is_mock=False)
    assert first["input_tokens"]==10 and duplicate["input_tokens"]==10
    assert first["total_tokens"]==15 and first["estimated_cost"] is None
    summary=ledger.summary()
    assert summary["calls"]==1 and summary["live_calls"]==1 and summary["total_tokens"]==15
    engine.dispose()

def test_postgres_usage_ledger_validates_and_summarizes_mock_calls():
    engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
    ledger=PostgreSQLUsageLedger("postgresql://unused",engine=engine)
    ledger.record(event_id="mock-1",provider="mock",is_mock=True,latency_ms=2.5)
    assert ledger.summary()["mock_calls"]==1
    with pytest.raises(UsageLedgerError):
        ledger.record(event_id="bad",provider="openai",input_tokens=-1)
    with pytest.raises(UsageLedgerError):
        ledger.record(event_id="bad-2",provider="openai",latency_ms=float("nan"))
    engine.dispose()

def test_usage_factory_selects_postgres_and_durable_sqlite(tmp_path,monkeypatch):
    import postgres_usage_ledger
    class Fake:
        def __init__(self,url):self.url=url
    monkeypatch.setattr(postgres_usage_ledger,"PostgreSQLUsageLedger",Fake)
    pg=create_usage_ledger({"GEOLINK_DATABASE_URL":"postgresql+psycopg://db/x"})
    assert isinstance(pg,Fake)
    local=create_usage_ledger({"GEOLINK_USAGE_DB_PATH":str(tmp_path/"usage.sqlite3")})
    assert local.__class__.__name__=="UsageLedger"

def test_usage_factory_fails_closed_for_missing_postgres_url():
    with pytest.raises(RuntimeError,match="requires GEOLINK_DATABASE_URL"):
        create_usage_ledger({"GEOLINK_USAGE_BACKEND":"postgresql"})
