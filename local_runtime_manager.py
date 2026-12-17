"""Read-only inspection of local compute resources and an optional Ollama service."""
from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path
from typing import Any


def _memory_info() -> tuple[int | None, int | None]:
    """Return physical/available RAM where the platform exposes sysconf values."""
    if not hasattr(os, "sysconf"):
        return None, None
    try:
        page_size = int(os.sysconf("SC_PAGE_SIZE"))
        total_pages = int(os.sysconf("SC_PHYS_PAGES"))
        available_pages = int(os.sysconf("SC_AVPHYS_PAGES"))
        if page_size <= 0 or total_pages <= 0:
            return None, None
        total = page_size * total_pages
        available = page_size * available_pages if available_pages > 0 else None
        return total, available
    except (OSError, ValueError, TypeError, KeyError):
        return None, None


def _existing_directory(path: Path) -> Path:
    candidate = path.expanduser()
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate if candidate.is_dir() else Path.cwd()


class LocalRuntimeManager:
    """Collect bounded, read-only facts; does not install or launch anything."""

    def __init__(self, *, data_path: str = "data", ollama_gateway: Any | None = None) -> None:
        self.data_path = data_path
        self.ollama_gateway = ollama_gateway

    def inspect(self) -> dict[str, Any]:
        total_memory, available_memory = _memory_info()
        try:
            disk = shutil.disk_usage(_existing_directory(Path(self.data_path)))
            disk_info: dict[str, int | None] = {
                "total_bytes": disk.total,
                "free_bytes": disk.free,
            }
        except OSError:
            disk_info = {"total_bytes": None, "free_bytes": None}

        if self.ollama_gateway is None:
            ollama: dict[str, Any] = {
                "checked": False, "available": None, "models": [],
                "error": None,
            }
        else:
            result = self.ollama_gateway.inspect()
            raw_models = result.get("models", []) if isinstance(result, dict) else []
            models = [name[:200] for name in raw_models
                      if isinstance(name, str) and name.strip()][:100] if isinstance(raw_models, list) else []
            raw_error = result.get("error") if isinstance(result, dict) else "invalid_gateway_result"
            ollama = {
                "checked": True,
                "available": isinstance(result, dict) and result.get("available") is True,
                "models": models,
                "error": raw_error[:120] if isinstance(raw_error, str) else "invalid_gateway_result",
            }

        return {
            "schema_version": 1,
            "platform": platform.system() or "unknown",
            "cpu_count": os.cpu_count(),
            "memory": {
                "total_bytes": total_memory,
                "available_bytes": available_memory,
            },
            "disk": disk_info,
            "ollama": ollama,
            "limitations": [
                "Resource values are observational and may change immediately.",
                "Unavailable platform metrics are reported as null, never guessed.",
                "Ollama inspection is limited to the configured loopback endpoint.",
                "No software, model weights, or background services are installed or started.",
            ],
        }
