from upload_safety import safe_upload_destination


def test_upload_destination_ignores_client_path_and_stays_in_root(tmp_path):
    root = tmp_path / "uploads"
    root.mkdir()

    target = safe_upload_destination("../../workspace_data/private.txt", root)

    assert target.parent == root.resolve()
    assert target.suffix == ".txt"
    assert target.name != "private.txt"


def test_upload_destination_is_unique_for_repeated_client_names(tmp_path):
    first = safe_upload_destination("same.csv", tmp_path)
    second = safe_upload_destination("same.csv", tmp_path)

    assert first != second
    assert first.parent == second.parent == tmp_path.resolve()


def test_upload_destination_rejects_unsupported_or_missing_extension(tmp_path):
    for name in ("", "file", "payload.exe", "/etc/passwd"):
        try:
            safe_upload_destination(name, tmp_path)
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid upload name accepted: {name!r}")

def test_upload_size_is_bounded_before_file_write():
    from upload_safety import validate_upload_size

    validate_upload_size(5 * 1024 * 1024)
    for size in (-1, 5 * 1024 * 1024 + 1, True, "100"):
        try:
            validate_upload_size(size)
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid upload size accepted: {size!r}")
