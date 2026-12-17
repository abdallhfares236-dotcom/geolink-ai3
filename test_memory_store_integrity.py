import json

from memory_store import GeoLinkMemoryStore


class _OfflineEvolver:
    is_configured = False


def test_memory_snapshot_is_written_atomically(tmp_path):
    path = tmp_path / "memory.json"
    store = GeoLinkMemoryStore(
        evolver=_OfflineEvolver(),
        local_path=str(path),
        repo_path="state/memory.json",
    )

    result = store.save(store._default_state(), sync_github=False)

    assert result["ok"] is True
    assert json.loads(path.read_text(encoding="utf-8"))["schema_version"]
    assert list(tmp_path.glob(".memory.json.*.tmp")) == []


def test_orchestration_run_ids_are_collision_resistant(tmp_path):
    path = tmp_path / "memory.json"
    store = GeoLinkMemoryStore(
        evolver=_OfflineEvolver(),
        local_path=str(path),
        repo_path="state/memory.json",
    )

    first = store.record_orchestration_run(
        goal="first task",
        target_file="geolink_evolved_skills.py",
        ok=True,
        sync_github=False,
    )
    second = store.record_orchestration_run(
        goal="second task",
        target_file="geolink_evolved_skills.py",
        ok=True,
        sync_github=False,
    )

    state = store.load(prefer_remote=False)
    run_ids = [entry["run_id"] for entry in state["run_history"]]
    assert first["run"]["run_id"] == run_ids[0]
    assert second["run"]["run_id"] == run_ids[1]
    assert len(run_ids) == 2
    assert len(set(run_ids)) == 2
    assert all(run_id.startswith("run_") for run_id in run_ids)
