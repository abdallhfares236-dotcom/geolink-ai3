from pathlib import Path

from tools import read_tabular_or_json_file


def test_file_reader_allows_file_inside_configured_workspace(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "notes.txt"
    target.write_text("safe content", encoding="utf-8")
    monkeypatch.setenv("GEOLINK_ALLOWED_FILE_ROOTS", str(root))

    result = read_tabular_or_json_file(str(target))

    assert result["ok"] is True
    assert result["format"] == "text"
    assert result["preview"] == "safe content"


def test_file_reader_rejects_paths_outside_configured_workspace(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    secret = outside / "private.txt"
    secret.write_text("not for the agent", encoding="utf-8")
    monkeypatch.setenv("GEOLINK_ALLOWED_FILE_ROOTS", str(root))

    result = read_tabular_or_json_file(str(secret))

    assert result["ok"] is False
    assert "خارج" in result["error"]


def test_file_reader_rejects_symlink_escape(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    secret = outside / "private.txt"
    secret.write_text("secret", encoding="utf-8")
    link = root / "linked.txt"
    link.symlink_to(secret)
    monkeypatch.setenv("GEOLINK_ALLOWED_FILE_ROOTS", str(root))

    result = read_tabular_or_json_file(str(link))

    assert result["ok"] is False


def test_file_reader_rejects_oversized_and_unsupported_files(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    large = root / "large.txt"
    large.write_bytes(b"x" * (5 * 1024 * 1024 + 1))
    unsupported = root / "source.py"
    unsupported.write_text("print('no')", encoding="utf-8")
    monkeypatch.setenv("GEOLINK_ALLOWED_FILE_ROOTS", str(root))

    assert read_tabular_or_json_file(str(large))["ok"] is False
    assert read_tabular_or_json_file(str(unsupported))["ok"] is False


def test_file_reader_rejects_invalid_row_limit_without_raising(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "notes.txt"
    target.write_text("safe", encoding="utf-8")
    monkeypatch.setenv("GEOLINK_ALLOWED_FILE_ROOTS", str(root))

    result = read_tabular_or_json_file(str(target), max_rows="invalid")

    assert result["ok"] is False
    assert "max_rows" in result["error"]
