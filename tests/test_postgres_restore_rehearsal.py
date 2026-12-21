from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess


SCRIPT = Path(__file__).parents[1] / "scripts" / "postgres_restore_rehearsal.sh"


def _fake_postgres_tools(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("pg_restore", "createdb", "dropdb"):
        tool = bin_dir / name
        tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        tool.chmod(0o755)
    psql = bin_dir / "psql"
    psql.write_text("#!/bin/sh\necho 1\n", encoding="utf-8")
    psql.chmod(0o755)
    return {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "PGDATABASE": "geolink"}


def _run_restore(tmp_path: Path, checksum: str | None) -> subprocess.CompletedProcess[str]:
    backup = tmp_path / "geolink-test.dump"
    backup.write_bytes(b"fake postgres backup payload")
    if checksum is not None:
        backup.with_name(backup.name + ".sha256").write_text(checksum, encoding="ascii")
    return subprocess.run(
        ["bash", str(SCRIPT), str(backup)],
        env={**os.environ, **_fake_postgres_tools(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )


def test_restore_rehearsal_fails_closed_when_checksum_sidecar_is_missing(tmp_path):
    result = _run_restore(tmp_path, None)
    assert result.returncode != 0
    assert "sidecar is required" in result.stderr


def test_restore_rehearsal_rejects_malformed_checksum_before_database_creation(tmp_path):
    result = _run_restore(tmp_path, "not-a-sha256")
    assert result.returncode != 0
    assert "exactly 64 hexadecimal characters" in result.stderr


def test_restore_rehearsal_rejects_checksum_mismatch(tmp_path):
    result = _run_restore(tmp_path, "0" * 64)
    assert result.returncode != 0
    assert "verification failed" in result.stderr


def test_restore_rehearsal_accepts_valid_checksum_and_completes(tmp_path):
    payload = b"fake postgres backup payload"
    checksum = hashlib.sha256(payload).hexdigest()
    result = _run_restore(tmp_path, checksum)
    assert result.returncode == 0, result.stderr
    assert "Restore rehearsal succeeded" in result.stdout
