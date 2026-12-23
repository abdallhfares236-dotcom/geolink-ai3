import pytest


def test_portable_skill_context_opt_in_requires_postgres_before_queue_startup(tmp_path, monkeypatch):
    monkeypatch.setenv("GEOLINK_DB_PATH", str(tmp_path / "jobs.sqlite3"))
    monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "usage.sqlite3"))
    monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "mock")
    monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "sqlite")
    monkeypatch.setenv("GEOLINK_APPROVAL_BACKEND", "sqlite")
    monkeypatch.setenv("GEOLINK_PORTABLE_SKILL_CONTEXT_ENABLED", "true")
    monkeypatch.delenv("GEOLINK_DATABASE_URL", raising=False)

    from worker_service import build_default_service

    with pytest.raises(ValueError, match="requires PostgreSQL queue"):
        build_default_service()

    assert not (tmp_path / "jobs.sqlite3").exists()
