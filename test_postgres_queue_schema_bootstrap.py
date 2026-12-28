from __future__ import annotations

import pytest

from scripts import initialize_postgres_task_queue_schema as bootstrap


def test_queue_schema_bootstrap_requires_explicit_confirmation(monkeypatch):
    monkeypatch.delenv("GEOLINK_DATABASE_URL", raising=False)
    with pytest.raises(SystemExit) as error:
        bootstrap.main([])
    assert error.value.code == 2


def test_queue_schema_bootstrap_uses_explicit_initialization_and_closes(monkeypatch):
    calls = []

    class FakeQueue:
        def __init__(self, database_url, *, initialize):
            calls.append((database_url, initialize))

        def close(self):
            calls.append("closed")

    monkeypatch.setenv("GEOLINK_DATABASE_URL", "postgresql://user:pass@localhost/test")
    monkeypatch.setattr(bootstrap, "PostgreSQLTaskQueue", FakeQueue)

    assert bootstrap.main(["--confirm-schema-migration"]) == 0
    assert calls == [
        ("postgresql://user:pass@localhost/test", True),
        "closed",
    ]
