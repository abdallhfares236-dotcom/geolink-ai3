"""Offline tests for A2A/MCP live discovery preflight."""
import json

import external_agent_live_check as check


def test_missing_endpoints_are_reported_as_unconfigured(monkeypatch, capsys):
    for key in ("GEOLINK_A2A_BASE_URL", "GEOLINK_A2A_BEARER_TOKEN",
                "GEOLINK_MCP_ENDPOINT", "GEOLINK_MCP_BEARER_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    assert check.main([]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["services"]["a2a"]["state"] == "unconfigured"
    assert result["services"]["mcp"]["state"] == "unconfigured"
    assert result["remote_tool_calls"] == 0


def test_a2a_and_mcp_discovery_never_calls_remote_tools(monkeypatch, capsys):
    monkeypatch.setenv("GEOLINK_A2A_BASE_URL", "https://agent.example")
    monkeypatch.setenv("GEOLINK_MCP_ENDPOINT", "https://mcp.example/rpc")

    class FakeA2A:
        protocol_version = "1.0"
        def __init__(self, *args, **kwargs):
            pass
        def discover(self):
            return {"name": "research-agent", "skills": [{"id": "search"}]}

    class FakeTransport:
        def __init__(self, *args, **kwargs):
            pass

    class FakeMCP:
        def __init__(self, transport):
            pass
        def initialize(self):
            return {"protocolVersion": "2025-06-18"}
        def list_tool_proposals(self):
            return [{"name": "search", "status": "quarantined_review_required"}]

    monkeypatch.setattr(check, "A2AClient", FakeA2A)
    monkeypatch.setattr(check, "MCPHTTPTransport", FakeTransport)
    monkeypatch.setattr(check, "MCPClient", FakeMCP)
    assert check.main([]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["services"]["a2a"]["state"] == "reachable"
    assert result["services"]["mcp"]["tool_proposals"] == 1
    assert result["remote_tool_calls"] == 0


def test_configured_unreachable_agent_endpoint_fails_closed(monkeypatch, capsys):
    monkeypatch.setenv("GEOLINK_A2A_BASE_URL", "https://agent.example")
    monkeypatch.delenv("GEOLINK_MCP_ENDPOINT", raising=False)

    class BrokenA2A:
        def __init__(self, *args, **kwargs):
            pass
        def discover(self):
            raise RuntimeError("a2a.transport_failed")

    monkeypatch.setattr(check, "A2AClient", BrokenA2A)
    assert check.main([]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["services"]["a2a"]["state"] == "degraded"
