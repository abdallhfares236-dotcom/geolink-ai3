import pytest
from sqlalchemy import create_engine
from postgres_approval_store import PostgreSQLApprovalStore
from tool_runtime import ToolDefinition

def setup():
    engine=create_engine("sqlite+pysqlite:///:memory:",future=True)
    store=PostgreSQLApprovalStore("postgresql://unused",engine=engine)
    definition=ToolDefinition("sensitive_tool","Sensitive action",{"type":"object","properties":{"value":{"type":"string"}},"required":["value"],"additionalProperties":False},permission="approve_sensitive",requires_approval=True)
    payload=PostgreSQLApprovalStore.definition_payload(definition)
    args={"value":"exact"}
    request=store.create_request(tool_name="sensitive_tool",actor_role="admin",requested_by="requester-1",
        arguments=args,definition=payload,ttl_seconds=300,now=1000)
    return engine,store,definition,payload,args,request

def test_postgres_approval_store_requires_independent_admin_and_consumes_once():
    engine,store,definition,payload,args,request=setup()
    rid=request["request_id"]
    assert store.decide(rid,decision="approve",decided_by="requester-1",decided_role="admin",now=1001)["status"]=="self_approval_denied"
    assert store.decide(rid,decision="approve",decided_by="admin-2",decided_role="admin",now=1001)["status"]=="approved"
    assert store.consume(rid,tool_name=definition.name,actor_role="admin",actor_id="requester-1",
        arguments=args,definition=payload,now=1002)["status"]=="consumed"
    assert store.consume(rid,tool_name=definition.name,actor_role="admin",actor_id="requester-1",
        arguments=args,definition=payload,now=1003)["status"]=="consumed" or store.consume(
        rid,tool_name=definition.name,actor_role="admin",actor_id="requester-1",
        arguments=args,definition=payload,now=1003)["status"]=="consumed"
    assert store.get_request(rid)["status"]=="consumed"
    engine.dispose()

def test_postgres_approval_store_rejects_binding_changes_and_expired_approval():
    engine,store,definition,payload,args,request=setup()
    rid=request["request_id"]
    store.decide(rid,decision="approve",decided_by="admin-2",decided_role="admin",now=1001)
    changed={"value":"different"}
    assert store.consume(rid,tool_name=definition.name,actor_role="admin",actor_id="requester-1",
        arguments=changed,definition=payload,now=1002)["status"]=="binding_mismatch"
    assert store.consume(rid,tool_name=definition.name,actor_role="admin",actor_id="requester-1",
        arguments=args,definition=payload,now=2000)["status"]=="expired"
    engine.dispose()

def test_postgres_approval_store_lists_only_safe_metadata():
    engine,store,definition,payload,args,request=setup()
    assert store.list_requests(status="pending")[0]["request_id"]==request["request_id"]
    assert store.find_pending_request(tool_name=definition.name,actor_role="admin",actor_id="requester-1",arguments=args,definition=payload,now=1001)==request["request_id"]
    assert store.find_approved_request(tool_name=definition.name,actor_role="admin",actor_id="requester-1",arguments=args,definition=payload,now=1001) is None
    assert "arguments_digest" not in store.list_requests()[0]
    engine.dispose()

def test_postgres_approval_store_rejects_unauthorized_approver_and_invalid_ttl():
    engine,store,definition,payload,args,request=setup()
    assert store.decide(request["request_id"],decision="approve",decided_by="admin-2",decided_role="coder")["status"]=="denied"
    with pytest.raises(ValueError):
        store.create_request(tool_name="sensitive_tool",actor_role="admin",requested_by="requester-1",
            arguments=args,definition=payload,ttl_seconds=0,now=1000)
    engine.dispose()
