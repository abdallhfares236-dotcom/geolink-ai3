import pytest

from a2a_client import A2AClient, A2AError
from agent_consensus import AgentConsensus
from mcp_client import MCPClient, MCPError
from model_tool_loop import ModelToolLoop, ToolLoopError
from provider_health import (
    ProviderHealth, ProviderHealthRegistry, RouteCandidate, choose_route, route_score,
)
from tool_interop import ToolInteropAdapter
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


class FakeMCPTransport:
    def __init__(self):
        self.calls = []

    def request(self, message):
        self.calls.append(message)
        method = message["method"]
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": message["id"], "result": {
                "protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "test"}
            }}
        if method == "notifications/initialized":
            return {}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": message["id"], "result": {"tools": [
                {"name": "search.web", "description": "Search", "inputSchema": {
                    "type": "object", "properties": {"q": {"type": "string"}}
                }}
            ]}}
        if method == "tools/call":
            return {"jsonrpc": "2.0", "id": message["id"], "result": {"content": [{"type": "text", "text": "ok"}]}}
        raise AssertionError(method)


def test_mcp_discovers_quarantined_tools_and_calls_only_explicit_names():
    transport = FakeMCPTransport()
    client = MCPClient(transport)
    proposals = client.list_tool_proposals()
    assert proposals[0]["status"] == "quarantined_review_required"
    with pytest.raises(MCPError, match="mcp.tool_not_approved"):
        client.call_tool("search.web", {"q": "MCP"})
    client.approve_tool("search.web")
    assert client.call_tool("search.web", {"q": "MCP"})["content"][0]["text"] == "ok"
    client.list_tool_proposals()
    with pytest.raises(MCPError, match="mcp.tool_not_approved"):
        client.call_tool("search.web", {"q": "again"})
    assert [call["method"] for call in transport.calls] == [
        "initialize", "notifications/initialized", "tools/list",
        "tools/call", "tools/list",
    ]


def test_mcp_rejects_insecure_remote_endpoint():
    from mcp_client import MCPHTTPTransport
    with pytest.raises(MCPError):
        MCPHTTPTransport("http://example.com/mcp")


def test_a2a_agent_card_discovery_and_task_submission(monkeypatch):
    client = A2AClient("https://agent.example")
    seen = []
    def fake_request(url, *, method="GET", payload=None, idempotency_key=None):
        seen.append((url, method, payload))
        if method == "GET":
            return {"name": "research-agent", "url": "https://agent.example/rpc", "skills": []}
        return {"jsonrpc": "2.0", "id": payload["id"], "result": {"accepted": True}}
    monkeypatch.setattr(client, "_request", fake_request)
    card = client.discover()
    result = client.send_message({"role": "user", "parts": [{"text": "review"}]}, message_id="m-1")
    assert card["name"] == "research-agent"
    assert result["result"]["accepted"] is True
    assert seen[1][0] == "https://agent.example/rpc"


def test_a2a_rejects_cross_origin_agent_endpoint(monkeypatch):
    client = A2AClient("https://agent.example")
    monkeypatch.setattr(client, "_request", lambda *a, **k: {
        "name": "evil", "url": "https://other.example/rpc", "skills": []
    })
    with pytest.raises(A2AError):
        client.discover()


def test_provider_health_separates_configuration_from_reachability():
    registry = ProviderHealthRegistry()
    configured = registry.set_configured("gemini", True)
    assert configured.state == "configured"
    assert registry.get("gemini").state == "configured"
    reachable = registry.probe("gemini", lambda: True)
    assert reachable.state == "reachable"
    degraded = registry.probe("gemini", lambda: False)
    assert degraded.state == "degraded"


def test_route_scoring_enforces_hard_policy_gates_and_stable_selection():
    healthy = ProviderHealth("local", "reachable", 12.0)
    candidate = RouteCandidate("local", .8, .9, 1.0, .9, 1.0, healthy)
    assert route_score(candidate) == pytest.approx(.89)
    selected = choose_route(
        [candidate], allowed_providers={"local"}, required_capabilities={"text"},
        capabilities_by_provider={"local": {"text"}}, budget_available=True,
    )
    assert selected.provider_id == "local"
    with pytest.raises(ValueError):
        choose_route([candidate], allowed_providers={"local"}, required_capabilities=set(),
                     capabilities_by_provider={"local": {"text"}}, budget_available=False)


def _tool_stack():
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="research.lookup", description="Look up a topic.",
            input_schema={"type": "object", "properties": {"query": {"type": "string"}},
                          "required": ["query"], "additionalProperties": False},
            permission="read", idempotent=True,
        ),
        handler=lambda query: {"found": query},
    )
    return registry, ToolExecutionEngine(registry, mode="live")


def test_model_tool_loop_runs_governed_tool_then_returns_model_final():
    registry, engine = _tool_stack()
    interop = ToolInteropAdapter(registry)
    outputs = [
        {"tool_calls": [{"type": "function_call", "call_id": "c-1",
                         "name": "research.lookup", "arguments": {"query": "A2A"}}]},
        {"tool_calls": [], "text": "verified"},
    ]
    def generate(messages, round_index):
        return outputs[round_index]
    result = ModelToolLoop(interop, engine).run(
        generate, [{"role": "user", "content": "research"}], actor_role="researcher"
    )
    assert result["status"] == "completed"
    assert result["tool_calls"] == 1
    assert result["response"]["text"] == "verified"


def test_model_tool_loop_enforces_call_limit():
    registry, engine = _tool_stack()
    loop = ModelToolLoop(ToolInteropAdapter(registry), engine, max_tool_calls=1)
    def generate(messages, index):
        return {"tool_calls": [
            {"type": "function_call", "call_id": f"c-{index}",
             "name": "research.lookup", "arguments": {"query": "x"}},
            {"type": "function_call", "call_id": f"d-{index}",
             "name": "research.lookup", "arguments": {"query": "y"}},
        ]}
    with pytest.raises(ToolLoopError, match="loop.tool_call_limit"):
        loop.run(generate, [], actor_role="researcher")


def test_agent_consensus_requires_all_three_approvals():
    def approve(packet):
        return {"decision": "approve", "rationale": "checks passed", "evidence": ["test://ci"]}
    result = AgentConsensus({role: approve for role in ("proposer", "reviewer", "verifier")}).review(
        {"change": "safe"}
    )
    assert result["status"] == "approved"
    assert len(result["opinions"]) == 3
    assert result["evidence"] == ["test://ci"]


def test_agent_consensus_rejects_or_requires_revision_without_unanimity():
    agents = {
        "proposer": lambda p: {"decision": "approve", "rationale": "ok"},
        "reviewer": lambda p: {"decision": "revise", "rationale": "needs test"},
        "verifier": lambda p: {"decision": "approve", "rationale": "ok"},
    }
    result = AgentConsensus(agents).review({"change": "x"})
    assert result["status"] == "needs_revision"
    assert result["approved"] is False


def test_approved_mcp_tools_bridge_into_governed_registry_and_revoke_on_refresh():
    from mcp_client import MCPClient, MCPError, MCPToolBridge
    transport = FakeMCPTransport()
    client = MCPClient(transport)
    client.list_tool_proposals()
    registry = ToolRegistry()
    bridge = MCPToolBridge(client, registry, server_id="research")
    with pytest.raises(MCPError, match="mcp.tool_not_approved"):
        bridge.register_approved_tool("search.web")
    client.approve_tool("search.web")
    local_name = bridge.register_approved_tool("search.web")
    registered = registry.get(local_name)
    assert registered is not None
    assert registered.definition.requires_approval is True
    assert registered.definition.idempotent is False
    assert registered.handler is not None
    assert registered.handler(q="MCP")["content"][0]["text"] == "ok"
    client.list_tool_proposals()
    with pytest.raises(MCPError, match="mcp.tool_not_approved"):
        registered.handler(q="MCP")
