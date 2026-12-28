"""Container liveness probe for long-running GeoLink module processes."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys


def module_process_is_running(
    module: str,
    *,
    proc_root: str | Path = "/proc",
    current_pid: int | None = None,
) -> bool:
    """Return true only when another process has the exact python -m module."""
    if not isinstance(module, str) or not module or any(ch.isspace() for ch in module):
        raise ValueError("module must be a non-empty module name")
    own_pid = os.getpid() if current_pid is None else current_pid
    root = Path(proc_root)
    try:
        entries = tuple(root.iterdir())
    except OSError:
        return False
    for entry in entries:
        if not entry.name.isdigit() or int(entry.name) == own_pid:
            continue
        try:
            args = (entry / "cmdline").read_bytes().split(bytes([0]))
        except OSError:
            continue
        if len(args) >= 3 and args[1] == b"-m" and args[2].decode("utf-8", "ignore") == module:
            return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module", choices=("cloud_planner_service", "worker_service"))
    args = parser.parse_args(argv)
    if not module_process_is_running(args.module):
        print(f"GeoLink process is not running: {args.module}", file=sys.stderr)
        return 1
    print(f"GeoLink process is running: {args.module}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
