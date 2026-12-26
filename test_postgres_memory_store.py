from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine, text

from memory_store import ConcurrentMemoryUpdateError, MemoryStoreCorruptionError
from postgres_memory_store import PostgreSQLGeoLinkMemoryStore
from memory_store_backend_factory import create_memory_store


@pytest.fixture
def store():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    PostgreSQLGeoLinkMemoryStore.initialize_schema(engine)
    instance = PostgreSQLGeoLinkMemoryStore("postgresql://unused", engine=engine)
    try:
        yield instance
    finally:
        engine.dispose()


def test_postgres_adapter_round_trips_domain_state_and_version(store):
    state = store.load()
    assert state["_storage_version"] == 0
    state["projects"].append({"id": "project-1", "title": "GeoLink"})
    assert store.save(state)["ok"] is True
    assert state["_storage_version"] == 1
    assert store.load()["projects"][0]["title"] == "GeoLink"


def test_postgres_adapter_rejects_stale_snapshot(store):
    first = store.load()
    stale = store.load()
    first["episodic_notes"].append({"content": "new"})
    store.save(first)
    stale["episodic_notes"].append({"content": "stale"})
    with pytest.raises(ConcurrentMemoryUpdateError):
        store.save(stale)


def test_postgres_adapter_fails_closed_on_corrupt_json(store):
    with store.engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO geolink_memory_state(state_id, version, payload_json, updated_at)
            VALUES (1, 1, '{broken', 'now')
        """))
    with pytest.raises(MemoryStoreCorruptionError):
        store.load()


def test_runtime_constructor_does_not_create_schema():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        PostgreSQLGeoLinkMemoryStore("postgresql://unused", engine=engine)
        with pytest.raises(Exception):
            with engine.connect() as connection:
                connection.execute(text("SELECT * FROM geolink_memory_state"))
    finally:
        engine.dispose()


def test_factory_selects_postgres_or_durable_sqlite(tmp_path, monkeypatch):
    import postgres_memory_store

    class FakeStore:
        def __init__(self, url, evolver=None):
            self.url = url

    monkeypatch.setattr(postgres_memory_store, "PostgreSQLGeoLinkMemoryStore", FakeStore)
    selected = create_memory_store({"GEOLINK_DATABASE_URL": "postgresql+psycopg://db/x"})
    assert isinstance(selected, FakeStore)
    local = create_memory_store({"GEOLINK_MEMORY_DB": str(tmp_path / "memory.sqlite3")})
    assert local.__class__.__name__ == "GeoLinkMemoryStore"


def test_factory_fails_closed_when_postgres_is_explicit_without_url():
    with pytest.raises(RuntimeError, match="requires GEOLINK_DATABASE_URL"):
        create_memory_store({"GEOLINK_MEMORY_BACKEND": "postgresql"})


def test_factory_rejects_in_memory_sqlite():
    with pytest.raises(ValueError, match="durable file path"):
        create_memory_store({"GEOLINK_MEMORY_BACKEND": "sqlite", "GEOLINK_MEMORY_DB": ":memory:"})

def test_real_postgres_stale_snapshot_is_rejected_when_configured():
    import os

    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    engine_one = create_engine(url, future=True, pool_pre_ping=True)
    engine_two = create_engine(url, future=True, pool_pre_ping=True)
    try:
        PostgreSQLGeoLinkMemoryStore.initialize_schema(engine_one)
        with engine_one.begin() as connection:
            connection.execute(text("DELETE FROM geolink_memory_state WHERE state_id = 1"))
        first = PostgreSQLGeoLinkMemoryStore(url, engine=engine_one)
        second = PostgreSQLGeoLinkMemoryStore(url, engine=engine_two)
        state_a = first.load()
        state_b = second.load()
        state_a["episodic_notes"].append({"content": "writer-a"})
        first.save(state_a)
        state_b["episodic_notes"].append({"content": "stale-writer-b"})
        with pytest.raises(ConcurrentMemoryUpdateError):
            second.save(state_b)
        assert [n["content"] for n in second.load()["episodic_notes"]] == ["writer-a"]
    finally:
        with engine_one.begin() as connection:
            connection.execute(text("DELETE FROM geolink_memory_state WHERE state_id = 1"))
        engine_one.dispose()
        engine_two.dispose()
