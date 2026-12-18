"""Credential-safe live reachability check for configured GeoLink model providers.

This command performs bounded model-list / local Ollama health probes only.
It never sends prompts, invokes tools, or incurs model-inference charges.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from typing import Sequence

from model_gateway import ModelGateway
from provider_health import ProviderHealthRegistry
from provider_health_service import ProviderHealthService


def registered_provider_ids() -> list[str]:
    return sorted({*ModelGateway.PROVIDER_DEFAULTS.keys(), "ollama"})


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--providers",
        help="Comma-separated provider IDs; defaults to every registered live provider.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        help="Per-provider HTTP timeout in seconds (0.2–10; default: 3).",
    )
    parser.add_argument(
        "--require-all",
        action="store_true",
        help="Return failure when any selected provider lacks credentials or is unreachable.",
    )
    args = parser.parse_args(argv)

    selected = (
        [item.strip().lower() for item in args.providers.split(",") if item.strip()]
        if args.providers
        else registered_provider_ids()
    )
    if not selected or len(set(selected)) != len(selected):
        parser.error("provider selection must be non-empty and contain no duplicates")
    unknown = sorted(set(selected) - set(registered_provider_ids()))
    if unknown:
        parser.error("unknown provider IDs: " + ", ".join(unknown))

    health = ProviderHealthRegistry()
    service = ProviderHealthService(health=health, timeout_seconds=args.timeout)
    results = {provider: asdict(service.probe(provider)) for provider in selected}
    print(json.dumps({
        "mode": "health_only_no_inference",
        "providers": results,
        "summary": {
            "reachable": sum(item["state"] == "reachable" for item in results.values()),
            "unconfigured": sum(item["reason"] == "not_configured" for item in results.values()),
            "degraded_or_unknown": sum(
                item["state"] not in {"reachable", "unknown"}
                or (item["state"] == "unknown" and item["reason"] != "not_configured")
                for item in results.values()
            ),
        },
    }, ensure_ascii=False, sort_keys=True))

    missing = any(item["reason"] == "not_configured" for item in results.values())
    unhealthy = any(
        item["state"] not in {"reachable", "unknown"}
        or (item["state"] == "unknown" and item["reason"] != "not_configured")
        for item in results.values()
    )
    return 1 if unhealthy or (args.require_all and missing) else 0


if __name__ == "__main__":
    raise SystemExit(main())
