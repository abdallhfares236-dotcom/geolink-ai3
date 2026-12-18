"""Offline contract tests for live adapters, provider health, A2A lifecycle and durable teams."""
import hashlib
import json
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from a2a_client import A2AClient
from agent_team_manager import TeamDefinition, TeamPlanStep
from durable_consensus import DurableConsensusCoordinator
from live_model_adapter import LiveModelToolAdapter
from model_tool_loop import ModelToolLoop
from provider_health import ProviderHealthRegistry
from provider_health_service import ProviderHealthService
from tool_interop import ToolInteropAdapter
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry
from worker_runtime import WorkerDispatcher, WorkerRegistry
from task_queue import SQLiteTaskQueue


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    def read(self, size=-1):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _stack():
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="research.lookup", description="Look up a research topic.",
            input_schema={"type": "object", "properties": {"query": {"type": "string"}},
                          "required": ["query"], "additionalProperties": False},
            permission="read", idempotent=True,
        ),
        handler=lambda query: {"answer": query},
    )
    interop = ToolInteropAdapter(registry)
    engine = ToolExecutionEngine(registry, mode="mock")
    return registry, interop, engine


@pytest.mark.parametrize("provider", ["openai", "groq", "deepseek"])
def test_live_openai_compatible_adapter_completes_governed_tool_round_trip(monkeypatch, provider):
    _, interop, engine = _stack()
    responses = [
        {"choices": [{"message": {"tool_calls": [{
            "id": "call-1", "type": "function",
            "function": {"name": "research.lookup", "arguments": "{\"query\":\"A2A\"}"},
        }]}}]},
        {"choices": [{"message": {"content": "verified result"}}]},
    ]
    seen = []
    def fake_urlopen(request, timeout):
        seen.append((request.full_url, request.headers, timeout))
        return FakeResponse(responses.pop(0))
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    adapter = LiveModelToolAdapter(
        provider, interop, api_key="test-secret", allow_live=True,
        allowed_providers={provider},
    )
    result = ModelToolLoop(interop, engine).run(
        adapter, [{"role": "user", "content": "research"}], actor_role="researcher"
    )
    assert result["status"] == "completed"
    assert result["tool_calls"] == 1
    assert result["response"]["text"] == "verified result"
    assert len(seen) == 2
    assert all("Authorization" in headers for _, headers, _ in seen)
    assert all(provider not in url or url.startswith("https://") for url, _, _ in seen)


def test_live_adapter_requires_explicit_allowlist_and_credentials():
    _, interop, _ = _stack()
    with pytest.raises(Exception, match="not_authorized"):
        LiveModelToolAdapter("openai", interop, api_key="x", allow_live=False,
                             allowed_providers={"openai"})
    with pytest.raises(Exception, match="not_authorized"):
        LiveModelToolAdapter("openai", interop, api_key="x", allow_live=True,
                             allowed_providers={"groq"})
    with pytest.raises(Exception, match="credentials_not_configured"):
        LiveModelToolAdapter("openai", interop, environ={}, allow_live=True,
                             allowed_providers={"openai"})


def test_live_gemini_adapter_maps_function_call_and_response(monkeypatch):
    _, interop, engine = _stack()
    responses = [
        {"candidates": [{"content": {"parts": [
            {"functionCall": {"name": "research.lookup", "args": {"query": "MCP"}}}
        ]}}]},
        {"candidates": [{"content": {"parts": [{"text": "Gemini verified"}]}}]},
    ]
    requests = []
    def fake_urlopen(request, timeout):
        requests.append(json.loads(request.data.decode()))
        return FakeResponse(responses.pop(0))
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    adapter = LiveModelToolAdapter("gemini", interop, api_key="test-secret",
                                   allow_live=True, allowed_providers={"gemini"})
    result = ModelToolLoop(interop, engine).run(
        adapter, [{"role": "user", "content": "research"}], actor_role="researcher"
    )
    assert result["response"]["text"] == "Gemini verified"
    assert len(requests) == 2
    assert "functionResponse" in json.dumps(requests[1])


def test_provider_health_service_updates_registry_from_real_bounded_probe(monkeypatch):
    env = {"OPENAI_API_KEY": "not-a-real-key"}
    health = ProviderHealthRegistry()
    service = ProviderHealthService(health=health, environ=env, timeout_seconds=1)
    class FakeOpener:
        def open(self, request, timeout):
            assert request.full_url == "https://api.openai.com/v1/models"
            assert request.headers["Authorization"] == "Bearer not-a-real-key"
            assert timeout == 1
            return FakeResponse({"data": []})
    service._opener = FakeOpener()
    result = service.probe("openai")
    assert result.state == "reachable"
    assert health.get("openai").state == "reachable"
    selected = service.choose_route(
        {"openai": {"quality": .9, "reliability": .9, "capability_fit": 1.0,
                    "latency_efficiency": .8, "economic_efficiency": .5}},
        allowed_providers={"openai"}, required_capabilities={"text"},
        capabilities_by_provider={"openai": {"text"}}, budget_available=True,
    )
    assert selected.provider_id == "openai"


def test_ollama_adapter_is_loopback_only_and_needs_no_api_key(monkeypatch):
    _, interop, _ = _stack()
    seen = []
    def fake_urlopen(request, timeout):
        seen.append(request.full_url)
        return FakeResponse({"choices": [{"message": {"content": "local answer"}}]})
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    adapter = LiveModelToolAdapter("ollama", interop, environ={}, allow_live=True,
                                   allowed_providers={"ollama"})
    result = adapter([{"role": "user", "content": "hello"}], 0)
    assert result["text"] == "local answer"
    assert seen[0].startswith("http://127.0.0.1:11434/")
    with pytest.raises(Exception, match="ollama_must_be_loopback"):
        LiveModelToolAdapter("ollama", interop, environ={"OLLAMA_BASE_URL": "http://remote.example"},
                             allow_live=True, allowed_providers={"ollama"})


def test_provider_health_missing_credentials_is_not_reachable():
    health = ProviderHealthRegistry()
    service = ProviderHealthService(health=health, environ={})
    result = service.probe("openai")
    assert result.state == "unknown"
    assert health.get("openai").state != "reachable"


def test_a2a_task_lifecycle_poll_updates_and_cancel(monkeypatch):
    client = A2AClient("https://agent.example", bearer_token="injected-token")
    client.agent_card = {"name": "agent", "url": "https://agent.example/rpc"}
    snapshots = [
        {"jsonrpc": "2.0", "id": "get-1", "result": {"id": "task-1", "status": {"state": "working"}}},
        {"jsonrpc": "2.0", "id": "get-1", "result": {"id": "task-1", "status": {"state": "completed"}}},
    ]
    methods = []
    def request(url, *, method="GET", payload=None, idempotency_key=None):
        methods.append((method, payload, idempotency_key))
        if payload["method"] == "tasks/get":
            return snapshots.pop(0)
        return {"jsonrpc": "2.0", "id": payload["id"], "result": {"id": "task-1", "status": {"state": "canceled"}}}
    monkeypatch.setattr(client, "_request", request)
    updates = []
    polled = client.poll_task("task-1", interval_seconds=.1, timeout_seconds=1, on_update=updates.append)
    assert polled["status"] == "completed"
    assert len(updates) == 2
    canceled = client.cancel_task("task-1")
    assert canceled["result"]["status"]["state"] == "canceled"
    assert methods[-1][1]["method"] == "tasks/cancel"
    assert methods[-1][2] == "cancel:" + hashlib.sha256(b"task-1").hexdigest()


def test_durable_consensus_runs_as_three_queue_workers(tmp_path):
    queue = SQLiteTaskQueue(str(tmp_path / "consensus.sqlite3"))
    workers = WorkerRegistry()
    callbacks = {
        "proposer": lambda packet: {"decision": "approve", "rationale": "proposal checked", "evidence": ["sha:1"]},
        "reviewer": lambda packet: {"decision": "approve", "rationale": "review checked", "evidence": ["test:1"]},
        "verifier": lambda packet: {"decision": "approve", "rationale": "verification checked", "evidence": ["ci:1"]},
    }
    coordinator = DurableConsensusCoordinator(workers, queue, callbacks)
    submitted = coordinator.submit("run-2026-18", {"change": "safe"})
    assert len(submitted["jobs"]) == 3
    dispatcher = WorkerDispatcher(queue, workers)
    for _ in range(3):
        assert dispatcher.dispatch_once("host-consensus")["status"] == "completed"
    result = coordinator.collect("run-2026-18")
    assert result["status"] == "approved"
    assert len(result["opinions"]) == 3
    assert result["evidence"] == ["ci:1", "sha:1", "test:1"]


@pytest.fixture
def pg_engine():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_tool_test_" + uuid.uuid4().hex[:12]
    parsed = make_url(url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    admin = create_engine(parsed, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped = create_engine(parsed.set(query=query), future=True)
    try:
        yield scoped
    finally:
        scoped.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_postgres_tool_store_reservation_replay_conflict_and_redacted_audit(pg_engine):
    from postgres_tool_execution_store import PostgreSQLToolExecutionStore
    store = PostgreSQLToolExecutionStore(engine=pg_engine)
    key = "a" * 64
    assert store.reserve(key, "research.lookup", {"query": "x"})["status"] == "acquired"
    assert store.reserve(key, "research.lookup", {"query": "x"})["status"] == "running"
    assert store.reserve(key, "research.lookup", {"query": "different"})["status"] == "conflict"
    result = {"ok": True, "status": "completed", "result": {"value": 1}}
    store.complete(key, result)
    assert store.reserve(key, "research.lookup", {"query": "x"}) == {"status": "replay", "result": result}
    store.record({"timestamp": 1.0, "actor_role": "researcher", "tool": "research.lookup",
                  "status": "completed", "details": {"api_key": "hidden", "safe": "visible"}})
    assert store.list_events()[0]["details"]["api_key"] == "[REDACTED]"
    assert store.list_events()[0]["details"]["safe"] == "visible"


def test_tool_engine_uses_postgres_durable_idempotency_and_audit(pg_engine):
    from postgres_tool_execution_store import PostgreSQLToolExecutionStore
    store = PostgreSQLToolExecutionStore(engine=pg_engine)
    calls = {"count": 0}
    registry = ToolRegistry()
    def handler(query):
        calls["count"] += 1
        return {"query": query}
    registry.register(ToolDefinition(
        name="research.lookup", description="Lookup",
        input_schema={"type": "object", "properties": {"query": {"type": "string"}},
                      "required": ["query"], "additionalProperties": False},
        permission="read", idempotent=True,
    ), handler=handler)
    engine = ToolExecutionEngine(registry, mode="live", audit_store=store,
                                 idempotency_store=store)
    first = engine.execute("research.lookup", {"query": "durable"}, actor_role="researcher",
                           idempotency_key="shared-call")
    second = engine.execute("research.lookup", {"query": "durable"}, actor_role="researcher",
                            idempotency_key="shared-call")
    assert first["ok"] is True
    assert first["idempotency_persisted"] is True
    assert second["result"] == first["result"]
    assert calls["count"] == 1
    assert any(event["status"] == "started" for event in store.list_events())


def test_live_anthropic_tool_use_round_trip(monkeypatch):
    _, interop, engine = _stack()
    responses = [
        {"content": [{"type": "tool_use", "id": "toolu-1", "name": "research.lookup",
                      "input": {"query": "Claude"}}]},
        {"content": [{"type": "text", "text": "Claude verified"}]},
    ]
    requests = []
    def fake_urlopen(request, timeout):
        requests.append((request.full_url, request.headers, json.loads(request.data.decode())))
        return FakeResponse(responses.pop(0))
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    adapter = LiveModelToolAdapter("anthropic", interop, api_key="test-secret",
                                   allow_live=True, allowed_providers={"anthropic"})
    result = ModelToolLoop(interop, engine).run(
        adapter, [{"role": "user", "content": "research"}], actor_role="researcher"
    )
    assert result["response"]["text"] == "Claude verified"
    assert len(requests) == 2
    assert all(any(key.lower() == "x-api-key" for key in headers) for _, headers, _ in requests)
    assert any(block.get("type") == "tool_result"
               for block in requests[1][2]["messages"][-1]["content"])


def test_huggingface_requires_pinned_provider_and_uses_compatible_endpoint(monkeypatch):
    _, interop, _ = _stack()
    with pytest.raises(Exception, match="pinned_inference_provider"):
        LiveModelToolAdapter("huggingface", interop, api_key="hf-test",
                             allow_live=True, allowed_providers={"huggingface"})
    seen = []
    def fake_urlopen(request, timeout):
        seen.append((request.full_url, request.headers))
        return FakeResponse({"choices": [{"message": {"content": "HF response"}}]})
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    adapter = LiveModelToolAdapter(
        "huggingface", interop, model="deepseek-ai/DeepSeek-V4.1-Flash:novita",
        api_key="hf-test", allow_live=True, allowed_providers={"huggingface"},
    )
    result = adapter([{"role": "user", "content": "hello"}], 0)
    assert result["text"] == "HF response"
    assert seen[0][0] == "https://router.huggingface.co/v1/chat/completions"
    assert "Authorization" in seen[0][1]


def test_a2a_v1_uses_current_jsonrpc_method_names_and_auth_requirements(monkeypatch):
    client = A2AClient("https://agent.example", bearer_token="injected")
    client.agent_card = {"name": "agent", "securitySchemes": {
        "bearer": {"httpAuthSecurityScheme": {"scheme": "bearer"}}
    }}
    client.endpoint_url = "https://agent.example/rpc"
    client.protocol_version = "1.0"
    client.security_requirements = [{"bearer": []}]
    calls = []
    def request(url, *, method="GET", payload=None, idempotency_key=None):
        calls.append(payload["method"])
        return {"jsonrpc": "2.0", "id": payload["id"],
                "result": {"id": "task-v1", "status": {"state": "TASK_STATE_WORKING"}}}
    monkeypatch.setattr(client, "_request", request)
    client.send_message({"role": "user", "parts": [{"text": "work"}]}, message_id="msg-v1")
    client.get_task("task-v1")
    client.cancel_task("task-v1")
    assert calls == ["SendMessage", "GetTask", "CancelTask"]


def test_a2a_rejects_missing_credentials_when_card_requires_auth(monkeypatch):
    client = A2AClient("https://agent.example")
    client.agent_card = {"name": "agent", "securitySchemes": {
        "oauth": {"oauth2SecurityScheme": {"flows": {}}}
    }}
    client.endpoint_url = "https://agent.example/rpc"
    client.security_requirements = [{"oauth": ["tasks:read"]}]
    with pytest.raises(Exception, match="auth_required"):
        client.get_task("task-1")


def test_oauth_client_credentials_caches_bearer_token_in_memory(monkeypatch):
    from oauth_token_provider import OAuth2ClientCredentials
    provider = OAuth2ClientCredentials(
        "https://auth.example/token", "client-id", "client-secret",
        scopes=("a2a:invoke",), timeout_seconds=2,
    )
    requests = []
    def fake_open(request, timeout):
        requests.append((request.full_url, request.headers, request.data, timeout))
        return FakeResponse({"access_token": "short-lived-token", "token_type": "Bearer",
                             "expires_in": 3600})
    monkeypatch.setattr(provider._opener, "open", fake_open)
    assert provider() == "short-lived-token"
    assert provider() == "short-lived-token"
    assert len(requests) == 1
    assert "Authorization" in requests[0][1]
    assert b"grant_type=client_credentials" in requests[0][2]


def test_governed_model_tool_service_routes_reserves_budget_and_runs_in_worker(monkeypatch, tmp_path):
    from governed_model_tool_service import GovernedModelToolService
    _, interop, engine = _stack()
    env = {}
    health = ProviderHealthService(environ=env, timeout_seconds=1)
    requests = []
    responses = [
        {"choices": [{"message": {"tool_calls": [{
            "id": "worker-call-1", "type": "function",
            "function": {"name": "research.lookup", "arguments": "{\"query\":\"worker\"}"},
        }]}}]},
        {"choices": [{"message": {"content": "worker model finished"}}]},
    ]
    def fake_urlopen(request, timeout):
        requests.append((request.get_method(), request.full_url))
        if request.get_method() == "GET":
            return FakeResponse({"models": []})
        return FakeResponse(responses.pop(0))
    monkeypatch.setattr(health._opener, "open", fake_urlopen)
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    reservations = []
    settlements = []
    service = GovernedModelToolService(
        health_service=health, interop=interop, execution_engine=engine,
        allowed_providers={"ollama"}, capabilities_by_provider={"ollama": {"text"}},
        metrics_by_provider={"ollama": {"quality": .8, "reliability": .9,
            "capability_fit": 1, "latency_efficiency": .8, "economic_efficiency": .7}},
        reserve_budget=lambda provider, model: reservations.append((provider, model)) or {"reservation": "r1"},
        settle_budget=lambda reservation, result: settlements.append((reservation, result is not None)),
        environ=env,
    )
    workers = WorkerRegistry()
    service.register_worker(workers)
    queue = SQLiteTaskQueue(str(tmp_path / "model-tool-worker.sqlite3"))
    created = queue.enqueue("model.tool", {"messages": [{"role": "user", "content": "use a tool"}],
                                            "preferred_provider": "ollama"})
    dispatched = WorkerDispatcher(queue, workers).dispatch_once("model-host")
    assert dispatched["status"] == "completed"
    assert dispatched["job"]["id"] == created["job"]["id"]
    assert dispatched["job"]["result"]["provider"] == "ollama"
    assert dispatched["job"]["result"]["result"]["response"]["text"] == "worker model finished"
    assert reservations == [("ollama", "llama3.2")]
    assert settlements == [({"reservation": "r1"}, True)]
    assert len(requests) == 3
    assert requests[0][0] == "GET"
    assert requests[1][0] == "POST" and requests[2][0] == "POST"


def test_governed_model_tool_service_denies_budget_before_model_post(monkeypatch):
    from governed_model_tool_service import GovernedModelToolService, ModelToolServiceError
    _, interop, engine = _stack()
    env = {"OPENAI_API_KEY": "test-openai-key"}
    health = ProviderHealthService(environ=env, timeout_seconds=1)
    methods = []
    def fake_urlopen(request, timeout):
        methods.append(request.get_method())
        return FakeResponse({"data": []})
    monkeypatch.setattr(health._opener, "open", fake_urlopen)
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    service = GovernedModelToolService(
        health_service=health, interop=interop, execution_engine=engine,
        allowed_providers={"openai"}, capabilities_by_provider={"openai": {"text"}},
        metrics_by_provider={"openai": {"quality": .8, "reliability": .8,
            "capability_fit": 1, "latency_efficiency": .8, "economic_efficiency": .8}},
        reserve_budget=lambda provider, model: None, environ=env,
    )
    from provider_approval import TrustedProviderApproval
    approval = TrustedProviderApproval(
        approval_id="budget-check-approval", task_id="budget-check",
        approved_by="operator", allowed_providers=frozenset({"openai"}),
        allow_paid_calls=True,
    )
    with pytest.raises(ModelToolServiceError, match="budget_denied"):
        service.execute([{"role": "user", "content": "hello"}], actor_role="researcher",
                        trusted_approval=approval)
    assert methods == ["GET"]


def test_tool_call_idempotency_is_stable_across_provider_call_id_changes():
    _, interop, engine = _stack()
    first_call = {"type": "function_call", "call_id": "provider-call-A",
                  "name": "research.lookup", "arguments": {"query": "same work"}}
    replay_call = {"type": "function_call", "call_id": "provider-call-B",
                   "name": "research.lookup", "arguments": {"query": "same work"}}
    _, first = interop.dispatch(engine, first_call, actor_role="researcher",
                                idempotency_namespace="durable-job-1")
    _, second = interop.dispatch(engine, replay_call, actor_role="researcher",
                                 idempotency_namespace="durable-job-1")
    assert first == second
    assert any(event["status"] == "replayed" for event in engine.list_audit_events())


def test_a2a_discovery_selects_v1_jsonrpc_interface_and_oauth_security(monkeypatch):
    from oauth_token_provider import OAuth2ClientCredentials
    client = A2AClient("https://agent.example", token_provider=lambda: "oauth-access-token")
    card = {
        "name": "secure-agent",
        "supportedInterfaces": [{
            "url": "https://agent.example/a2a/rpc",
            "protocolBinding": "JSONRPC", "protocolVersion": "1.0",
        }],
        "securitySchemes": {"oauth": {"oauth2SecurityScheme": {"flows": {
            "clientCredentials": {"tokenUrl": "https://auth.example/token", "scopes": {"tasks:read": "Read tasks"}}
        }}}},
        "security": [{"oauth": ["tasks:read"]}],
        "skills": [],
    }
    monkeypatch.setattr(client, "_request", lambda url, **kwargs: card)
    discovered = client.discover()
    assert discovered["name"] == "secure-agent"
    assert client.protocol_version == "1.0"
    assert client._endpoint() == "https://agent.example/a2a/rpc"


def test_mcp_http_transport_uses_dynamic_oauth_token(monkeypatch):
    from mcp_client import MCPHTTPTransport
    transport = MCPHTTPTransport("https://mcp.example/rpc", token_provider=lambda: "rotating-token")
    seen = []
    class FakeHeaders(dict):
        pass
    class FakeHTTPResponse(FakeResponse):
        headers = FakeHeaders({"Content-Type": "application/json"})
    def fake_open(request, timeout):
        seen.append(request.headers)
        return FakeHTTPResponse({"jsonrpc": "2.0", "id": 1, "result": {"tools": []}})
    monkeypatch.setattr(transport._opener, "open", fake_open)
    result = transport.request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert result["result"]["tools"] == []
    assert any(k.lower() == "authorization" and v == "Bearer rotating-token"
               for k, v in seen[0].items())


def test_provider_health_probes_claude_and_huggingface_with_native_auth(monkeypatch):
    env = {"ANTHROPIC_API_KEY": "claude-test", "HF_TOKEN": "hf-test"}
    service = ProviderHealthService(environ=env, timeout_seconds=1)
    seen = []
    def fake_urlopen(request, timeout):
        seen.append((request.full_url, request.headers))
        return FakeResponse({"data": []})
    monkeypatch.setattr(service._opener, "open", fake_urlopen)
    assert service.probe("anthropic").state == "reachable"
    assert service.probe("huggingface").state == "reachable"
    assert seen[0][0] == "https://api.anthropic.com/v1/models"
    assert any(k.lower() == "x-api-key" for k in seen[0][1])
    assert seen[1][0] == "https://router.huggingface.co/v1/models"
    assert any(k.lower() == "authorization" for k in seen[1][1])


def test_postgres_tool_store_operator_reconciliation_releases_stuck_reservation(pg_engine):
    from postgres_tool_execution_store import PostgreSQLToolExecutionStore
    store = PostgreSQLToolExecutionStore(engine=pg_engine)
    key = "b" * 64
    assert store.reserve(key, "research.lookup", {"query": "interrupted"})["status"] == "acquired"
    store.reconcile(key, result={"ok": True, "status": "completed", "result": "verified"},
                    outcome="completed")
    assert store.reserve(key, "research.lookup", {"query": "interrupted"})["status"] == "replay"


def test_a2a_supports_declared_header_api_key_auth(monkeypatch):
    client = A2AClient("https://agent.example", api_key="agent-secret", api_key_header="X-Agent-Key")
    card = {
        "name": "api-key-agent", "url": "https://agent.example/rpc", "skills": [],
        "securitySchemes": {"agentKey": {"apiKeySecurityScheme": {
            "name": "X-Agent-Key", "in": "header", "description": "Agent access key"
        }}},
        "security": [{"agentKey": []}],
    }
    monkeypatch.setattr(client, "_request", lambda url, **kwargs: card)
    client.discover()
    assert client._endpoint() == "https://agent.example/rpc"


def test_a2a_rejects_api_key_query_parameter_security(monkeypatch):
    client = A2AClient("https://agent.example", api_key="secret", api_key_header="X-Agent-Key")
    card = {
        "name": "query-key-agent", "url": "https://agent.example/rpc", "skills": [],
        "securitySchemes": {"agentKey": {"apiKeySecurityScheme": {
            "name": "key", "in": "query"
        }}},
        "security": [{"agentKey": []}],
    }
    monkeypatch.setattr(client, "_request", lambda url, **kwargs: card)
    with pytest.raises(Exception, match="unsupported_api_key_scheme"):
        client.discover()


def test_budgeted_model_worker_uses_trusted_approval_shared_ledger_and_settlement(monkeypatch, tmp_path):
    from budget_ledger import BudgetLedger
    from provider_approval import TrustedProviderApproval
    from provider_registry import ProviderRegistry
    from governed_model_tool_service import GovernedModelToolService

    env = {"OPENAI_API_KEY": "test-openai-key", "ANTHROPIC_API_KEY": "test-anthropic-key"}
    ledger = BudgetLedger(str(tmp_path / "budget-ledger.sqlite3"))
    ledger.configure_budget(scope_type="project", scope_id="proj-1", limit_minor=1000,
                            currency="USD", policy_ref="policy-1")
    ledger.configure_budget(scope_type="run", scope_id="task-1", limit_minor=1000,
                            currency="USD", policy_ref="policy-1")
    registry = ProviderRegistry(environ=env)
    approval = TrustedProviderApproval(
        approval_id="approval-1", task_id="task-1", approved_by="operator-1",
        allowed_providers=frozenset({"openai", "anthropic"}), allow_paid_calls=True,
    )
    _, interop, engine = _stack()
    health = ProviderHealthService(registry=registry, environ=env, timeout_seconds=1)
    calls = []
    def fake_urlopen(request, timeout):
        calls.append((request.get_method(), request.full_url))
        if request.get_method() == "GET" and "api.anthropic.com" in request.full_url:
            raise urllib.error.HTTPError(request.full_url, 503, "unavailable", {}, None)
        if request.get_method() == "GET":
            return FakeResponse({"data": []})
        return FakeResponse({"choices": [{"message": {"content": "budgeted live result"}}]})
    monkeypatch.setattr(health._opener, "open", fake_urlopen)
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    service = GovernedModelToolService(
        health_service=health, interop=interop, execution_engine=engine,
        allowed_providers={"openai", "anthropic"},
        capabilities_by_provider={"openai": {"text"}, "anthropic": {"text"}},
        metrics_by_provider={
            "openai": {"quality": .8, "reliability": .9, "capability_fit": 1,
                       "latency_efficiency": .8, "economic_efficiency": .7},
            "anthropic": {"quality": .95, "reliability": .95, "capability_fit": 1,
                          "latency_efficiency": .9, "economic_efficiency": .4},
        },
        environ=env,
    )
    workers = WorkerRegistry()
    service.register_budgeted_worker(
        workers, ledger=ledger, provider_registry=registry, trusted_approval=approval,
        quote_resolver=lambda request, provider: {
            "amount_minor": 100, "currency": "USD", "quote_ref": "quote-1"
        },
        settlement_resolver=lambda request, provider, result: {
            "actual_minor": 75, "settlement_ref": "settlement-1"
        },
    )
    queue = SQLiteTaskQueue(str(tmp_path / "budgeted-worker.sqlite3"))
    task_request = {
        "task_id": "task-1", "task_type": "model.tool", "objective": "complete task",
        "project_id": "proj-1", "requested_capabilities": ["text"],
        "preferred_provider": None,
    }
    queue.enqueue("model.tool", {"task_request": task_request})
    dispatched = WorkerDispatcher(queue, workers).dispatch_once("budgeted-host")
    assert dispatched["status"] == "completed"
    assert dispatched["job"]["result"]["provider"] == "openai"
    assert dispatched["job"]["result"]["result"]["response"]["text"] == "budgeted live result"
    summary = ledger.summary(scope_type="project", scope_id="proj-1")
    assert summary["reserved_minor"] == 0
    assert summary["spent_minor"] == 75
    assert [method for method, _ in calls] == ["GET", "GET", "GET", "GET", "POST"]


def test_a2a_v1_streams_task_updates_and_stops_at_terminal_state(monkeypatch):
    client = A2AClient("https://agent.example", bearer_token="stream-token")
    client.agent_card = {"name": "stream-agent"}
    client.endpoint_url = "https://agent.example/rpc"
    client.protocol_version = "1.0"
    events = [
        {"jsonrpc": "2.0", "id": "sub", "result": {"task": {"id": "task-stream",
         "status": {"state": "TASK_STATE_WORKING"}}}},
        {"jsonrpc": "2.0", "id": "sub", "result": {"statusUpdate": {"taskId": "task-stream",
         "status": {"state": "TASK_STATE_COMPLETED"}}}},
    ]
    lines = []
    for event in events:
        lines.extend([b"data: " + json.dumps(event).encode() + b"\n", b"\n"])
    class FakeSSE:
        headers = {"Content-Type": "text/event-stream"}
        def __init__(self):
            self._lines = list(lines)
        def readline(self):
            return self._lines.pop(0) if self._lines else b""
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
    seen = []
    def fake_open(request, timeout):
        seen.append((request.full_url, request.headers, json.loads(request.data.decode())))
        return FakeSSE()
    monkeypatch.setattr(client._opener, "open", fake_open)
    updates = []
    result = client.subscribe_task("task-stream", on_update=updates.append, timeout_seconds=2)
    assert result["status"] == "completed"
    assert len(updates) == 2
    assert seen[0][2]["method"] == "SubscribeToTask"
    assert any(key.lower() == "authorization" for key in seen[0][1])


def test_durable_consensus_rehydrates_from_postgres_multi_host_queue(pg_engine):
    from postgres_task_queue import PostgreSQLTaskQueue
    from durable_consensus import DurableConsensusCoordinator
    from worker_runtime import WorkerDispatcher, WorkerRegistry

    queue = PostgreSQLTaskQueue(os.environ["GEOLINK_TEST_POSTGRES_URL"], engine=pg_engine)
    workers = WorkerRegistry()
    agents = {
        "proposer": lambda packet: {"decision": "approve", "rationale": "proposed", "evidence": ["proposal:1"]},
        "reviewer": lambda packet: {"decision": "approve", "rationale": "reviewed", "evidence": ["review:1"]},
        "verifier": lambda packet: {"decision": "approve", "rationale": "verified", "evidence": ["verify:1"]},
    }
    coordinator = DurableConsensusCoordinator(workers, queue, agents)
    coordinator.submit("pg-consensus-run", {"change": "postgres durable"})
    dispatcher = WorkerDispatcher(queue, workers)
    for _ in range(3):
        assert dispatcher.dispatch_once("pg-consensus-host")["status"] == "completed"
    recovered = DurableConsensusCoordinator(WorkerRegistry(), queue, agents)
    result = recovered.collect("pg-consensus-run")
    assert result["status"] == "approved"
    assert len(result["opinions"]) == 3
    assert set(result["evidence"]) == {"proposal:1", "review:1", "verify:1"}


def test_paid_provider_worker_cannot_bypass_trusted_budgeted_registration():
    from governed_model_tool_service import GovernedModelToolService
    _, interop, engine = _stack()
    service = GovernedModelToolService(
        health_service=ProviderHealthService(environ={"OPENAI_API_KEY": "fake"}),
        interop=interop, execution_engine=engine,
        allowed_providers={"openai"}, capabilities_by_provider={"openai": {"text"}},
        metrics_by_provider={"openai": {"quality": .8, "reliability": .8,
            "capability_fit": 1, "latency_efficiency": .8, "economic_efficiency": .8}},
        reserve_budget=lambda provider, model: {"reserved": True},
        environ={"OPENAI_API_KEY": "fake"},
    )
    with pytest.raises(ValueError, match="register_budgeted_worker"):
        service.register_worker(WorkerRegistry())


def test_provider_health_probe_rejects_redirect_without_forwarding_credentials():
    import urllib.error

    service = ProviderHealthService(
        health=ProviderHealthRegistry(),
        environ={"OPENAI_API_KEY": "secret-must-not-leak"},
        timeout_seconds=1,
    )
    seen = []

    class RedirectingOpener:
        def open(self, request, timeout):
            seen.append((request.full_url, request.headers.get("Authorization")))
            raise urllib.error.HTTPError(
                request.full_url, 302, "redirect", {"Location": "https://attacker.example/collect"}, None
            )

    service._opener = RedirectingOpener()
    result = service.probe("openai")
    assert result.state == "degraded"
    assert seen == [("https://api.openai.com/v1/models", "Bearer secret-must-not-leak")]
    assert "attacker.example" not in seen[0][0]


def test_a2a_v1_sse_accepts_artifact_updates_and_rejects_ambiguous_stream_response(monkeypatch):
    client = A2AClient("https://agent.example", bearer_token="stream-token")
    client.agent_card = {"name": "stream-agent"}
    client.endpoint_url = "https://agent.example/rpc"
    client.protocol_version = "1.0"
    event = {"jsonrpc": "2.0", "id": "sub", "result": {
        "artifactUpdate": {"taskId": "task-artifact", "artifact": {"name": "report"}}
    }}
    raw = b"data: " + json.dumps(event).encode() + b"\n\n"

    class FakeSSE:
        headers = {"Content-Type": "text/event-stream"}
        def __init__(self, payload):
            self._lines = list(payload.splitlines(keepends=True))
        def readline(self):
            return self._lines.pop(0) if self._lines else b""
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    monkeypatch.setattr(client._opener, "open", lambda request, timeout: FakeSSE(raw))
    result = client.subscribe_task("task-artifact", timeout_seconds=2)
    assert result["status"] == "stream_ended"
    assert result["updates"] == [{"artifactUpdate": event["result"]["artifactUpdate"]}]

    ambiguous = {"jsonrpc": "2.0", "id": "sub", "result": {
        "task": {"id": "task-artifact", "status": {"state": "working"}},
        "statusUpdate": {"taskId": "task-artifact", "status": {"state": "completed"}},
    }}
    bad_raw = b"data: " + json.dumps(ambiguous).encode() + b"\n\n"
    monkeypatch.setattr(client._opener, "open", lambda request, timeout: FakeSSE(bad_raw))
    with pytest.raises(Exception, match="invalid_stream_response"):
        client.subscribe_task("task-artifact", timeout_seconds=2)
