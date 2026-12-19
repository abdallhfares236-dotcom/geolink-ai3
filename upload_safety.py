"""Safe temporary upload path generation."""
from __future__ import annotations

from pathlib import Path
from uuid import uuid4


_ALLOWED_UPLOAD_SUFFIXES = {".csv", ".json", ".txt", ".png", ".jpg", ".jpeg", ".webp"}


def safe_upload_destination(filename: str, upload_dir: str | Path) -> Path:
    """Ignore the client-supplied path/stem and generate a unique path under upload_dir."""
    if not isinstance(filename, str) or not filename.strip():
        raise ValueError("upload filename is required")
    suffix = Path(filename.replace("\\", "/")).suffix.lower()
    if suffix not in _ALLOWED_UPLOAD_SUFFIXES:
        raise ValueError("unsupported upload extension")
    root = Path(upload_dir).expanduser().resolve()
    target = (root / f"{uuid4().hex}{suffix}").resolve()
    if target.parent != root:
        raise ValueError("upload destination escaped the upload root")
    return target
