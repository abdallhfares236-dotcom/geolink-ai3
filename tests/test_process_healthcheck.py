from pathlib import Path

from scripts.process_healthcheck import module_process_is_running


def _write_cmdline(proc_root: Path, pid: int, *args: str) -> None:
    process = proc_root / str(pid)
    process.mkdir()
    (process / "cmdline").write_bytes(bytes([0]).join(item.encode() for item in args) + bytes([0]))


def test_process_healthcheck_detects_exact_module_process(tmp_path):
    _write_cmdline(tmp_path, 101, "python", "-m", "worker_service")
    assert module_process_is_running("worker_service", proc_root=tmp_path, current_pid=999)


def test_process_healthcheck_ignores_its_own_probe_process(tmp_path):
    _write_cmdline(tmp_path, 999, "python", "-m", "worker_service")
    assert not module_process_is_running("worker_service", proc_root=tmp_path, current_pid=999)


def test_process_healthcheck_does_not_match_substrings_or_other_invocation_forms(tmp_path):
    _write_cmdline(tmp_path, 101, "python", "-m", "other_worker_service")
    _write_cmdline(tmp_path, 102, "python", "-c", "worker_service")
    assert not module_process_is_running("worker_service", proc_root=tmp_path, current_pid=999)


def test_process_healthcheck_returns_false_when_proc_root_is_unavailable(tmp_path):
    missing = tmp_path / "missing"
    assert not module_process_is_running("worker_service", proc_root=missing, current_pid=999)
