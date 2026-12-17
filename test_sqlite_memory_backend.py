import json

import pytest

from memory_store import (
    ConcurrentMemoryUpdateError,
    GeoLinkMemoryStore,
    MemoryStoreCorruptionError,
)


class _OfflineEvolver:
    is_configured = False


def test_sqlite_backend_migrates_legacy_json_once(tmp_path):
    legacy_path = tmp_path / "platform_memory.json"
    database_path = tmp_path / "platform_memory.sqlite3"
    legacy_state = {
        "schema_version": "1.5",
        "projects": [{"id": "project-1", "title": "Legacy project"}],
        "run_history": [],
        "skills_catalog": [],
        "metrics": {"total_runs": 0},
    }
    legacy_path.write_text(json.dumps(legacy_state), encoding="utf-8")

    store = GeoLinkMemoryStore(
        evolver=_OfflineEvolver(),
        local_path=str(legacy_path),
        database_path=str(database_path),
    )
    migrated = store.load(prefer_remote=False)

    assert migrated["projects"][0]["id"] == "project-1"
    assert migrated["_storage_version"] == 1
    assert database_path.exists()
    assert json.loads(legacy_path.read_text(encoding="utf-8")) == legacy_state

    reopened = GeoLinkMemoryStore(
        evolver=_OfflineEvolver(),
        database_path=str(database_path),
    )
    assert reopened.load(prefer_remote=False)["projects"][0]["title"] == "Legacy project"


def test_sqlite_backend_rejects_stale_concurrent_snapshot(tmp_path):
    database_path = str(tmp_path / "platform_memory.sqlite3")
    legacy_path = str(tmp_path / "legacy-memory.json")
    first_store = GeoLinkMemoryStore(
        evolver=_OfflineEvolver(), local_path=legacy_path, database_path=database_path
    )
    second_store = GeoLinkMemoryStore(
        evolver=_OfflineEvolver(), local_path=legacy_path, database_path=database_path
    )

    first_snapshot = first_store.load(prefer_remote=False)
    stale_snapshot = second_store.load(prefer_remote=False)
    initial_version = first_snapshot["_storage_version"]
    first_snapshot["metrics"]["total_runs"] = 7
    first_store.save(first_snapshot, sync_github=False)

    stale_snapshot["metrics"]["total_runs"] = 99
    with pytest.raises(ConcurrentMemoryUpdateError):
        second_store.save(stale_snapshot, sync_github=False)

    final_state = first_store.load(prefer_remote=False)
    assert final_state["metrics"]["total_runs"] == 7
    assert final_state["_storage_version"] == initial_version + 1


def test_sqlite_backend_advances_version_for_repeated_saves(tmp_path):
    store = GeoLinkMemoryStore(
        evolver=_OfflineEvolver(),
        database_path=str(tmp_path / "platform_memory.sqlite3"),
    )
    state = store.load(prefer_remote=False)
    store.save(state, sync_github=False)
    first_version = state["_storage_version"]
    state["metrics"]["total_runs"] = 1
    store.save(state, sync_github=False)

    assert state["_storage_version"] == first_version + 1
    assert store.load(prefer_remote=False)["metrics"]["total_runs"] == 1


def test_sqlite_migration_fails_closed_on_corrupt_legacy_json(tmp_path):
    legacy_path = tmp_path / "platform_memory.json"
    legacy_path.write_text("{broken-json", encoding="utf-8")
    store = GeoLinkMemoryStore(
        evolver=_OfflineEvolver(),
        local_path=str(legacy_path),
        database_path=str(tmp_path / "platform_memory.sqlite3"),
    )

    with pytest.raises(MemoryStoreCorruptionError):
        store.load(prefer_remote=False)

    assert legacy_path.read_text(encoding="utf-8") == "{broken-json"


def test_memory_remote_reads_and_github_sync_are_opt_in(tmp_path):
    class TrackingEvolver:
        is_configured = True

        def __init__(self):
            self.read_calls = 0
            self.write_calls = 0

        def read_file(self, path):
            self.read_calls += 1
            return json.dumps({"projects": [{"id": "remote"}]}), "remote-sha"

        def update_or_create_file(self, **kwargs):
            self.write_calls += 1
            return {"ok": True, "commit_sha": "remote-write-sha"}

    evolver = TrackingEvolver()
    store = GeoLinkMemoryStore(
        evolver=evolver,
        database_path=str(tmp_path / "platform_memory.sqlite3"),
    )

    state = store.load()
    store.save(state)
    store.sync_training_log({"status": "local-only"})
    store.record_orchestration_run(
        goal="local-only run",
        target_file="geolink_evolved_skills.py",
        ok=True,
    )

    assert evolver.read_calls == 0
    assert evolver.write_calls == 0
    assert store.load(prefer_remote=False)["run_history"]
