"""CLI entry point for GeoLink's autonomous cloud evolution shift.

The runner fails closed with a clear diagnostic if required evolution components
are unavailable. It never commits or pushes repository changes by itself.
"""
from __future__ import annotations

import json
import sys
from typing import Any


def main() -> int:
    try:
        from cloud_evolution_runner import run_cloud_evolution_pipeline
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "status": "blocked",
                    "stage": "import",
                    "error": f"{type(exc).__name__}: {exc}",
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2

    try:
        result: Any = run_cloud_evolution_pipeline()
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "status": "failed",
                    "stage": "execution",
                    "error": f"{type(exc).__name__}: {exc}",
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1

    if not isinstance(result, dict):
        print("Cloud evolution runner returned a non-object result.", file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
