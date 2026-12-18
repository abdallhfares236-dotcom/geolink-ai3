"""Read-only live discovery preflight for configured A2A and MCP endpoints.

A2A discovery fetches the Agent Card only. MCP initializes a protocol session
and lists tool proposals, but never approves or invokes remote tools.
"""
from __future__ import annotations

import argparse
import json
import os
from typing import Sequence

from a2a_client import A2AClient
from mcp_client import MCPClient, MCPHTTPTransport


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--require-all", action="store_true",
                        help="Fail if either A2A or MCP endpoint is not configured.")
    args = parser.parse_args(argv)
    if not 0.2 <= args.timeout <= 15:
        parser.error("--timeout must be between 0.2 and 15 seconds")

    report = {}
    a2a_url = os.environ.get("GEOLINK_A2A_BASE_URL", "").strip()
    if not a2a_url:
        report["a2a"] = {"state": "unconfigured"}
    else:
        try:
            client = A2AClient(
                a2a_url,
                bearer_token=os.environ.get("GEOLINK_A2A_BEARER_TOKEN") or None,
                timeout=args.timeout,
            )
            card = client.discover()
            report["a2a"] = {
                "state": "reachable",
                "agent_name": str(card.get("name", ""))[:160],
                "protocol_version": client.protocol_version,
                "skills_count": len(card.get("skills", [])),
                "auth_configured": bool(os.environ.get("GEOLINK_A2A_BEARER_TOKEN")),
            }
        except Exception as exc:
            report["a2a"] = {"state": "degraded", "reason": str(exc)[:120]}

    mcp_url = os.environ.get("GEOLINK_MCP_ENDPOINT", "").strip()
    if not mcp_url:
        report["mcp"] = {"state": "unconfigured"}
    else:
        try:
            transport = MCPHTTPTransport(
                mcp_url,
                bearer_token=os.environ.get("GEOLINK_MCP_BEARER_TOKEN") or None,
                timeout=args.timeout,
            )
            client = MCPClient(transport)
            initialized = client.initialize()
            proposals = client.list_tool_proposals()
            report["mcp"] = {
                "state": "reachable",
                "protocol_version": initialized.get("protocolVersion"),
                "tool_proposals": len(proposals),
                "tools_invoked": 0,
                "auth_configured": bool(os.environ.get("GEOLINK_MCP_BEARER_TOKEN")),
            }
        except Exception as exc:
            report["mcp"] = {"state": "degraded", "reason": str(exc)[:120]}

    counts = {
        state: sum(item["state"] == state for item in report.values())
        for state in ("reachable", "unconfigured", "degraded")
    }
    print(json.dumps({
        "mode": "read_only_agent_discovery",
        "services": report,
        "summary": counts,
        "remote_tool_calls": 0,
    }, ensure_ascii=False, sort_keys=True))
    return 1 if counts["degraded"] or (args.require_all and counts["unconfigured"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
