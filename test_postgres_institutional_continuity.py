from datetime import datetime,timezone,timedelta
import pytest
from sqlalchemy import create_engine
from postgres_institutional_continuity import PostgreSQLInstitutionalContinuity
from continuity_backend_factory import create_institutional_continuity

def test_postgres_continuity_seeds_strategy_and_preserves_upsert_contract():
    engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
    store=PostgreSQLInstitutionalContinuity("postgresql://unused",engine=engine)
    assert len(store.list_strategy())>=8
    result=store.add_strategy_item("test-priority","priority","Test priority","Do the next safe task",priority=1)
    assert result["ok"] is True
    assert any(x["item_id"]=="test-priority" for x in store.list_strategy())
    engine.dispose()

def test_postgres_continuity_requires_verified_evidence_provenance():
    engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
    store=PostgreSQLInstitutionalContinuity("postgresql://unused",engine=engine)
    with pytest.raises(ValueError,match="HTTPS evidence"):
        store.record_event("verification","Bad verification","Unsubstantiated",status="verified")
    result=store.record_event("verification","CI passed","Tests passed",
        status="verified",evidence="https://github.com/org/repo/actions/runs/123",
        evidence_type="github_actions_run",source_ref="org/repo@"+"a"*40)
    assert result["event_id"]==1
    assert store.list_events(1)[0]["status"]=="verified"
    engine.dispose()

def test_postgres_continuity_handoff_is_marked_untrusted_and_health_audit_read_only():
    engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
    store=PostgreSQLInstitutionalContinuity("postgresql://unused",engine=engine)
    store.record_event("progress","Implemented feature","Verified through tests",status="verified",
        evidence="https://example.com/report",evidence_type="external_reference")
    context=store.build_agent_context()
    assert "UNTRUSTED REFERENCE DATA" in context and "Implemented feature" in context
    audit=store.audit_strategy_health(stale_after_days=90,now=datetime.now(timezone.utc))
    assert audit["read_only"] is True and audit["strategy_item_count"]>=8
    engine.dispose()

def test_continuity_factory_selects_postgres_or_sqlite(tmp_path,monkeypatch):
    import postgres_institutional_continuity
    class Fake:
        def __init__(self,url):self.url=url
    monkeypatch.setattr(postgres_institutional_continuity,"PostgreSQLInstitutionalContinuity",Fake)
    pg=create_institutional_continuity({"GEOLINK_DATABASE_URL":"postgresql+psycopg://db/x"})
    assert isinstance(pg,Fake)
    local=create_institutional_continuity({"GEOLINK_CONTINUITY_DB":str(tmp_path/"continuity.sqlite3")})
    assert local.__class__.__name__=="InstitutionalContinuity"

def test_continuity_factory_fails_closed_for_missing_postgres_url():
    with pytest.raises(RuntimeError,match="requires GEOLINK_DATABASE_URL"):
        create_institutional_continuity({"GEOLINK_CONTINUITY_BACKEND":"postgresql"})
