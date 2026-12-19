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

def validate_upload_size(size_bytes: int, max_bytes: int = 5 * 1024 * 1024) -> None:
    """Reject invalid or oversized uploads before reading their full content."""
    if (isinstance(size_bytes, bool) or not isinstance(size_bytes, int)
            or size_bytes < 0 or size_bytes > max_bytes):
        raise ValueError("حجم المرفق غير صالح أو يتجاوز الحد المسموح (5 MiB)")
