from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, text

from continuity_backend_factory import create_institutional_continuity
from postgres_institutional_continuity import PostgreSQLInstitutionalContinuity


def sqlite_schema(engine):
    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TABLE continuity_strategy (
                item_id TEXT PRIMARY KEY, category TEXT NOT NULL, title TEXT NOT NULL,
                content TEXT NOT NULL, priority INTEGER NOT NULL, status TEXT NOT NULL,
                source_ref TEXT, updated_at TEXT NOT NULL
            )
        """))
        connection.execute(text("""
            CREATE TABLE continuity_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL,
                title TEXT NOT NULL, detail TEXT NOT NULL, status TEXT NOT NULL,
                evidence TEXT, evidence_type TEXT, source_ref TEXT,
                verified_at TEXT, created_at TEXT NOT NULL
            )
        """))
        connection.execute(text("""
            CREATE TABLE geolink_schema_migrations (
                version TEXT PRIMARY KEY, applied_at TEXT NOT NULL
            )
        """))
        connection.execute(text("""
            INSERT INTO geolink_schema_migrations(version, applied_at)
            VALUES ('20261226_institutional_continuity', '2026-12-26T00:00:00+00:00')
        """))


def test_runtime_adapter_requires_migration_and_never_creates_schema():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with pytest.raises(RuntimeError, match="apply migrations"):
        PostgreSQLInstitutionalContinuity("postgresql://unused", engine=engine)
    tables = set(__import__("sqlalchemy").inspect(engine).get_table_names())
    assert tables == set()
    engine.dispose()


def test_runtime_adapter_preserves_strategy_event_and_handoff_contracts():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    sqlite_schema(engine)
    store = PostgreSQLInstitutionalContinuity("postgresql://unused", engine=engine)
    assert len(store.list_strategy()) >= 8
    created = store.add_strategy_item(
        "test-priority", "priority", "Test priority", "Persist shared priority",
        priority=1,
    )
    assert created["ok"] is True
    event = store.record_event(
        "progress", "Test progress", "Persisted by shared backend",
        status="verified", evidence="https://example.com/evidence",
        evidence_type="external_reference",
    )
    assert event["event_id"] == 1
    context = store.build_agent_context()
    assert "UNTRUSTED REFERENCE DATA" in context
    assert "Test progress" in context
    health = store.audit_strategy_health(
        stale_after_days=90, now=datetime.now(timezone.utc)
    )
    assert health["read_only"] is True
    assert health["strategy_item_count"] >= 9
    engine.dispose()


def test_runtime_adapter_rejects_invalid_github_evidence_provenance():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    sqlite_schema(engine)
    store = PostgreSQLInstitutionalContinuity("postgresql://unused", engine=engine)
    with pytest.raises(ValueError, match="matching repository/run URL"):
        store.record_event(
            "verification", "Fake CI", "Unverified claim", status="verified",
            evidence="https://github.com/other/repo/actions/runs/123",
            evidence_type="github_actions_run",
            source_ref="abdallhfares236-dotcom/geolink-ai3@" + "a" * 40,
        )
    engine.dispose()


def test_factory_selects_shared_postgres_and_fails_closed_without_url(tmp_path, monkeypatch):
    import postgres_institutional_continuity

    class FakeStore:
        def __init__(self, url):
            self.url = url

    monkeypatch.setattr(postgres_institutional_continuity, "PostgreSQLInstitutionalContinuity", FakeStore)
    shared = create_institutional_continuity({
        "GEOLINK_CONTINUITY_BACKEND": "postgresql",
        "GEOLINK_DATABASE_URL": "postgresql+psycopg://db/geolink",
    })
    assert isinstance(shared, FakeStore)
    assert shared.url == "postgresql+psycopg://db/geolink"
    with pytest.raises(RuntimeError, match="GEOLINK_DATABASE_URL"):
        create_institutional_continuity({"GEOLINK_CONTINUITY_BACKEND": "postgresql"})
    local = create_institutional_continuity({
        "GEOLINK_CONTINUITY_DB": str(tmp_path / "continuity.sqlite3")
    })
    assert local.__class__.__name__ == "InstitutionalContinuity"


def test_postgres_continuity_persists_across_independent_connections():
    import os
    database_url = os.environ.get("GEOLINK_TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("PostgreSQL integration URL is not configured")
    from scripts.apply_institutional_continuity_migration import apply_migration

    apply_migration(database_url)
    first = PostgreSQLInstitutionalContinuity(database_url)
    second = PostgreSQLInstitutionalContinuity(database_url)
    marker = "continuity-" + __import__("uuid").uuid4().hex
    first.add_strategy_item(marker, "priority", "Cross-process persistence", marker, priority=1)
    assert any(item["item_id"] == marker for item in second.list_strategy())
    first.close()
    second.close()


def test_factory_auto_mode_rejects_non_postgres_database_url():
    with pytest.raises(ValueError, match="supported PostgreSQL URL"):
        create_institutional_continuity({
            "GEOLINK_CONTINUITY_BACKEND": "auto",
            "GEOLINK_DATABASE_URL": "mysql://db/geolink",
        })


def test_factory_auto_selects_postgres_only_when_explicitly_requested():
    import postgres_institutional_continuity

    class FakeStore:
        def __init__(self, url):
            self.url = url

    original = postgres_institutional_continuity.PostgreSQLInstitutionalContinuity
    postgres_institutional_continuity.PostgreSQLInstitutionalContinuity = FakeStore
    try:
        selected = create_institutional_continuity({
            "GEOLINK_CONTINUITY_BACKEND": "auto",
            "GEOLINK_DATABASE_URL": "postgresql+psycopg://db/geolink",
        })
        assert isinstance(selected, FakeStore)
    finally:
        postgres_institutional_continuity.PostgreSQLInstitutionalContinuity = original


def test_factory_defaults_to_sqlite_even_if_queue_database_url_exists(tmp_path):
    selected = create_institutional_continuity({
        "GEOLINK_DATABASE_URL": "postgresql+psycopg://db/geolink",
        "GEOLINK_CONTINUITY_DB": str(tmp_path / "local.sqlite3"),
    })
    assert selected.__class__.__name__ == "InstitutionalContinuity"


def test_runtime_adapter_rejects_unrecorded_migration_version():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    sqlite_schema(engine)
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM geolink_schema_migrations"))
    with pytest.raises(RuntimeError, match="migration version is not recorded"):
        PostgreSQLInstitutionalContinuity("postgresql://unused", engine=engine)
    engine.dispose()
