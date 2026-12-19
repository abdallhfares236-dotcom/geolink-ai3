import os, uuid
import pytest
from postgres_tool_stores import PostgresApprovalStore, PostgresToolAuditStore

@pytest.mark.skipif(not os.getenv("GEOLINK_TEST_POSTGRES_URL"),reason="PostgreSQL integration URL is not configured")
def test_postgres_tool_approval_round_trip_is_exact_and_single_use():
    store=PostgresApprovalStore(os.environ["GEOLINK_TEST_POSTGRES_URL"])
    actor="test-"+uuid.uuid4().hex
    args={"value":"approved"}
    definition={"name":"demo.write","permission":"propose_change"}
    request=store.create_request(tool_name="demo.write",actor_role="general",requested_by=actor,
        arguments=args,definition=definition)
    assert store.find_pending_request(tool_name="demo.write",actor_role="general",actor_id=actor,
        arguments=args,definition=definition)==request["request_id"]
    assert store.decide(request["request_id"],decision="approve",decided_by="admin-test",decided_role="admin")["ok"]
    approved=store.find_approved_request(tool_name="demo.write",actor_role="general",actor_id=actor,
        arguments=args,definition=definition)
    assert approved==request["request_id"]
    assert store.consume(approved,tool_name="demo.write",actor_role="general",actor_id=actor,
        arguments={"value":"changed"},definition=definition)["status"]=="binding_mismatch"
    assert store.consume(approved,tool_name="demo.write",actor_role="general",actor_id=actor,
        arguments=args,definition=definition)["ok"]
    assert not store.consume(approved,tool_name="demo.write",actor_role="general",actor_id=actor,
        arguments=args,definition=definition)["ok"]
    assert store.get_request(approved)["status"]=="consumed"

@pytest.mark.skipif(not os.getenv("GEOLINK_TEST_POSTGRES_URL"),reason="PostgreSQL integration URL is not configured")
def test_postgres_tool_audit_store_redacts_secrets():
    store=PostgresToolAuditStore(os.environ["GEOLINK_TEST_POSTGRES_URL"])
    event_id=store.record({"timestamp":1800000000.0,"actor_role":"general","tool":"demo.write",
        "status":"completed","details":{"api_key":"never-store-this","safe":"visible"}})
    assert event_id
    event=store.list_events(limit=1)[0]
    assert event["details"]["api_key"]=="[REDACTED]"
    assert event["details"]["safe"]=="visible"
    assert "never-store-this" not in str(event)

@pytest.mark.skipif(not os.getenv("GEOLINK_TEST_POSTGRES_URL"),reason="PostgreSQL integration URL is not configured")
def test_postgres_approval_preview_hides_sensitive_arguments():
    store=PostgresApprovalStore(os.environ["GEOLINK_TEST_POSTGRES_URL"])
    actor="preview-"+uuid.uuid4().hex
    request=store.create_request(tool_name="demo.write",actor_role="general",requested_by=actor,
        arguments={"method":"POST","url":"https://private.example","api_key":"hidden","count":2},
        definition={"name":"demo.write"})
    preview=store.get_request(request["request_id"])["arguments_preview"]
    assert preview["method"]=="POST" and preview["count"]==2
    assert preview["url"]=="[HIDDEN]" and preview["api_key"]=="[HIDDEN]"
