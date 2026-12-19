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

def test_file_reader_default_root_excludes_private_workspace_files(tmp_path, monkeypatch):
    monkeypatch.delenv("GEOLINK_ALLOWED_FILE_ROOTS", raising=False)
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    private_root = tmp_path / "workspace_data"
    upload_root = private_root / "uploads"
    upload_root.mkdir(parents=True)
    private_file = private_root / "secrets.txt"
    private_file.write_text("private", encoding="utf-8")
    upload_file = upload_root / "user.txt"
    upload_file.write_text("uploaded", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert read_tabular_or_json_file(str(private_file))["ok"] is False
    assert read_tabular_or_json_file(str(upload_file))["ok"] is True
