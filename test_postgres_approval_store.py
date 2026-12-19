import os
import uuid
import pytest
from approval_store import ApprovalStore
from approval_backend_factory import create_approval_store

def test_approval_factory_selects_postgres_or_sqlite(tmp_path,monkeypatch):
    import postgres_approval_store
    class Fake:
        def __init__(self,url):self.url=url
    monkeypatch.setattr(postgres_approval_store,"PostgreSQLApprovalStore",Fake)
    pg=create_approval_store({"GEOLINK_DATABASE_URL":"postgresql+psycopg://db/x"})
    assert isinstance(pg,Fake)
    local=create_approval_store({"GEOLINK_APPROVAL_DB_PATH":str(tmp_path/"approval.sqlite3")})
    assert isinstance(local,ApprovalStore)

def test_approval_factory_fails_closed_for_invalid_configuration():
    with pytest.raises(RuntimeError,match="requires GEOLINK_DATABASE_URL"):
        create_approval_store({"GEOLINK_APPROVAL_BACKEND":"postgresql"})
    with pytest.raises(ValueError,match="durable file"):
        create_approval_store({"GEOLINK_APPROVAL_DB_PATH":":memory:"})

def test_postgres_approval_store_full_single_use_contract():
    url=os.environ.get("GEOLINK_TEST_POSTGRES_URL")
    if not url:pytest.skip("PostgreSQL integration URL is not configured")
    from postgres_approval_store import PostgreSQLApprovalStore
    store=PostgreSQLApprovalStore(url)
    definition={"name":"safe_echo","permission":"execute_safe","requires_approval":True,
                "idempotent":True,"input_schema":{"type":"object","properties":{"value":{"type":"string"}}}}
    args={"value":"cloud-shared"}
    requester="requester-"+uuid.uuid4().hex[:12]
    request=store.create_request(tool_name="safe_echo",actor_role="general",requested_by=requester,
        arguments=args,definition=definition,ttl_seconds=120)
    assert request["status"]=="pending"
    assert store.decide(request["request_id"],decision="approve",decided_by="admin-reviewer",
        decided_role="admin")["ok"] is True
    consumed=store.consume(request["request_id"],tool_name="safe_echo",actor_role="general",
        actor_id=requester,arguments=args,definition=definition)
    assert consumed["ok"] is True and consumed["status"]=="consumed"
    replay=store.consume(request["request_id"],tool_name="safe_echo",actor_role="general",
        actor_id=requester,arguments=args,definition=definition)
    assert replay["ok"] is False
    assert store.get_request(request["request_id"])["status"]=="consumed"

def test_postgres_approval_store_rejects_self_approval_and_binding_changes():
    url=os.environ.get("GEOLINK_TEST_POSTGRES_URL")
    if not url:pytest.skip("PostgreSQL integration URL is not configured")
    from postgres_approval_store import PostgreSQLApprovalStore
    store=PostgreSQLApprovalStore(url)
    definition={"name":"safe_echo","permission":"execute_safe","requires_approval":True,
                "idempotent":True,"input_schema":{"type":"object","properties":{"value":{"type":"string"}}}}
    args={"value":"original"};requester="requester-"+uuid.uuid4().hex[:12]
    req=store.create_request(tool_name="safe_echo",actor_role="general",requested_by=requester,
        arguments=args,definition=definition,ttl_seconds=120)
    assert store.decide(req["request_id"],decision="approve",decided_by=requester,
        decided_role="admin")["status"]=="self_approval_denied"
    assert store.decide(req["request_id"],decision="approve",decided_by="admin-reviewer",
        decided_role="admin")["ok"] is True
    mismatch=store.consume(req["request_id"],tool_name="safe_echo",actor_role="general",
        actor_id=requester,arguments={"value":"tampered"},definition=definition)
    assert mismatch["status"]=="binding_mismatch"



def test_authenticated_approval_service_uses_shared_postgres_backend():
    url = os.environ.get("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("PostgreSQL integration URL is not configured")
    from postgres_approval_store import PostgreSQLApprovalStore
    from approval_service import AuthenticatedApprovalService

    store = PostgreSQLApprovalStore(url)
    requester = "requester-" + uuid.uuid4().hex[:12]
    definition = {
        "name": "safe_echo",
        "permission": "execute_safe",
        "requires_approval": True,
        "idempotent": True,
        "input_schema": {"type": "object", "properties": {"value": {"type": "string"}}},
    }
    arguments = {"value": "authenticated-postgres"}
    service = AuthenticatedApprovalService(
        store,
        principal_provider=lambda: {
            "authenticated": True, "subject": "admin-" + uuid.uuid4().hex[:8], "role": "admin",
        },
    )
    request = service.request(
        tool_name="safe_echo", actor_role="general", requested_by=requester,
        arguments=arguments, definition=definition, ttl_seconds=120,
    )
    decision = service.decide(request["request_id"], decision="approve", reason="integration test")
    assert decision["ok"] is True and decision["status"] == "approved"
    consumed = service.consume(
        request["request_id"], tool_name="safe_echo", actor_role="general",
        actor_id=requester, arguments=arguments, definition=definition,
    )
    assert consumed["ok"] is True and consumed["status"] == "consumed"



def test_tool_execution_engine_consumes_postgres_approval_before_live_handler():
    url = os.environ.get("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("PostgreSQL integration URL is not configured")
    from postgres_approval_store import PostgreSQLApprovalStore
    from approval_service import AuthenticatedApprovalService
    from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry

    store = PostgreSQLApprovalStore(url)
    requester = "requester-" + uuid.uuid4().hex[:12]
    registry = ToolRegistry()
    definition = ToolDefinition(
        name="test.sensitive",
        description="Integration-only approved operation.",
        input_schema={
            "type": "object",
            "properties": {"value": {"type": "string", "maxLength": 80}},
            "required": ["value"],
            "additionalProperties": False,
        },
        permission="execute_safe",
        requires_approval=True,
        idempotent=True,
    )
    calls = []
    registry.register(definition, handler=lambda value: calls.append(value) or {"echo": value})
    engine = ToolExecutionEngine(
        registry, mode="live", approval_store=store, max_runtime_sec=2,
    )
    approval = engine.request_approval(
        "test.sensitive", {"value": "approved-on-postgres"},
        actor_role="general", requested_by=requester,
    )
    assert approval["ok"] is True
    service = AuthenticatedApprovalService(
        store,
        principal_provider=lambda: {
            "authenticated": True, "subject": "admin-" + uuid.uuid4().hex[:8], "role": "admin",
        },
    )
    decision = service.decide(approval["request_id"], decision="approve")
    assert decision["ok"] is True
    result = engine.execute(
        "test.sensitive", {"value": "approved-on-postgres"},
        actor_role="general", approval_request_id=approval["request_id"],
        actor_id=requester,
    )
    assert result["ok"] is True and result["status"] == "completed"
    assert calls == ["approved-on-postgres"]
    replay = engine.execute(
        "test.sensitive", {"value": "approved-on-postgres"},
        actor_role="general", approval_request_id=approval["request_id"],
        actor_id=requester,
    )
    assert replay["ok"] is False
    assert replay["status"] == "approval_consumed"
    assert calls == ["approved-on-postgres"]


def test_postgres_approval_store_finds_only_exact_live_requests():
    url = os.environ.get("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("PostgreSQL integration URL is not configured")
    from postgres_approval_store import PostgreSQLApprovalStore

    store = PostgreSQLApprovalStore(url)
    requester = "requester-" + uuid.uuid4().hex[:12]
    definition = {
        "name": "safe_echo",
        "permission": "execute_safe",
        "requires_approval": True,
        "idempotent": True,
        "input_schema": {"type": "object", "properties": {"value": {"type": "string"}}},
    }
    arguments = {"value": "exact"}
    request = store.create_request(
        tool_name="safe_echo", actor_role="general", requested_by=requester,
        arguments=arguments, definition=definition, ttl_seconds=120,
    )
    lookup = {
        "tool_name": "safe_echo", "actor_role": "general", "actor_id": requester,
        "arguments": arguments, "definition": definition,
    }
    assert store.find_pending_request(**lookup) == request["request_id"]
    assert store.find_approved_request(**lookup) is None
    assert store.find_pending_request(**{**lookup, "arguments": {"value": "changed"}}) is None

    assert store.decide(
        request["request_id"], decision="approve", decided_by="reviewer-" + uuid.uuid4().hex[:8],
        decided_role="admin",
    )["ok"] is True
    assert store.find_pending_request(**lookup) is None
    assert store.find_approved_request(**lookup) == request["request_id"]


def test_agent_human_approval_lifecycle_roundtrips_postgres():
    url = os.environ.get("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("PostgreSQL integration URL is not configured")
    from agent_engine import GeoLinkAgentEngine
    from approval_service import AuthenticatedApprovalService
    from postgres_approval_store import PostgreSQLApprovalStore
    from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry

    class NeverGateway:
        MODE_PROFILES = {"متكيف": {}}

    requester = "agent-" + uuid.uuid4().hex[:16]
    admin = "admin-" + uuid.uuid4().hex[:12]
    store = PostgreSQLApprovalStore(url)
    calls = []
    handler = lambda value: calls.append(value) or {"written": value}
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="test.pg_sensitive_write",
            description="PostgreSQL approval lifecycle integration test",
            input_schema={
                "type": "object",
                "properties": {"value": {"type": "string", "maxLength": 50}},
                "required": ["value"],
                "additionalProperties": False,
            },
            permission="propose_change",
            requires_approval=True,
        ),
        handler=handler,
    )
    runtime = ToolExecutionEngine(registry, mode="live", approval_store=store)
    agent = GeoLinkAgentEngine(
        gateway=NeverGateway(), tools=[handler], tool_execution_engine=runtime,
        tool_actor_id=requester,
    )

    first, first_ok = agent._execute_tool_call(
        "test.pg_sensitive_write", {"value": "pg-approved"}, handler, "coder",
    )
    duplicate, duplicate_ok = agent._execute_tool_call(
        "test.pg_sensitive_write", {"value": "pg-approved"}, handler, "coder",
    )
    assert first_ok is False and first["status"] == "approval_pending"
    assert duplicate_ok is False
    assert duplicate["approval_request_id"] == first["approval_request_id"]
    assert calls == []

    service = AuthenticatedApprovalService(
        store,
        principal_provider=lambda: {
            "authenticated": True, "subject": admin, "role": "admin",
        },
    )
    decision = service.decide(first["approval_request_id"], decision="approve")
    assert decision["ok"] is True

    completed, completed_ok = agent._execute_tool_call(
        "test.pg_sensitive_write", {"value": "pg-approved"}, handler, "coder",
    )
    assert completed_ok is True
    assert completed["status"] == "completed"
    assert calls == ["pg-approved"]
    assert store.get_request(first["approval_request_id"])["status"] == "consumed"
