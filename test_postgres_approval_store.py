from __future__ import annotations

import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from approval_service import AuthenticatedApprovalService
from postgres_approval_store import PostgreSQLApprovalStore
from portable_skill_approval_admin import decide_portable_skill_approval, list_portable_skill_approvals


DATABASE_URL = os.getenv("GEOLINK_TEST_POSTGRES_URL", "").strip()
pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="GEOLINK_TEST_POSTGRES_URL is not configured",
)


@pytest.fixture
def store():
    parsed = make_url(DATABASE_URL)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    schema = "geolink_approvals_" + uuid.uuid4().hex[:12]
    admin = create_engine(parsed, future=True)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query).render_as_string(hide_password=False)
    engine = create_engine(scoped_url, pool_pre_ping=True, future=True)
    PostgreSQLApprovalStore.initialize_schema(engine)
    approval_store = PostgreSQLApprovalStore(scoped_url, engine=engine)
    yield approval_store
    engine.dispose()
    with admin.begin() as connection:
        connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
    admin.dispose()


def create_request(store, *, requested_by="worker:portable-skill"):
    return store.create_request(
        tool_name="skill.portable.activate",
        actor_role="admin",
        requested_by=requested_by,
        arguments={"skill_name": "safe-research", "sha256": "a" * 64},
        definition={
            "name": "skill.portable.activate", "version": 1,
            "activation_mode": "instruction_context_only",
            "tool_grants": [], "network_access": False, "code_execution": False,
        },
        ttl_seconds=300,
        now=time.time(),
    )


def decide_as_admin(store):
    return AuthenticatedApprovalService(
        store,
        principal_provider=lambda: {
            "authenticated": True, "subject": "human-admin", "role": "admin",
        },
    )


def binding():
    return {
        "tool_name": "skill.portable.activate",
        "actor_role": "admin",
        "actor_id": "worker:portable-skill",
        "arguments": {"skill_name": "safe-research", "sha256": "a" * 64},
        "definition": {
            "name": "skill.portable.activate", "version": 1,
            "activation_mode": "instruction_context_only",
            "tool_grants": [], "network_access": False, "code_execution": False,
        },
    }


def test_postgres_store_authenticates_admin_and_consumes_exact_binding_once(store):
    request = create_request(store)
    service = decide_as_admin(store)
    assert service.decide(request["request_id"], decision="approve")["status"] == "approved"
    assert store.get_request(request["request_id"])["decided_by"] == "human-admin"
    assert service.consume(request["request_id"], **binding())["status"] == "consumed"
    assert service.consume(request["request_id"], **binding())["status"] == "consumed"
    assert store.get_request(request["request_id"])["status"] == "consumed"


def test_postgres_store_rejects_self_approval_and_binding_mismatch(store):
    request = create_request(store, requested_by="human-admin")
    service = decide_as_admin(store)
    assert service.decide(request["request_id"], decision="approve")["status"] == "self_approval_denied"
    request2 = create_request(store)
    assert service.decide(request2["request_id"], decision="approve")["status"] == "approved"
    wrong = binding()
    wrong["arguments"] = {"skill_name": "other-skill", "sha256": "b" * 64}
    assert service.consume(request2["request_id"], **wrong)["status"] == "binding_mismatch"
    assert store.get_request(request2["request_id"])["status"] == "approved"


def test_postgres_store_expiry_and_rejection_are_terminal(store):
    expired = create_request(store)
    assert store.decide(
        expired["request_id"], decision="approve", decided_by="human-admin",
        decided_role="admin", now=expired["expires_at"] + 1,
    )["status"] == "expired"
    rejected = create_request(store)
    assert store.decide(
        rejected["request_id"], decision="reject", decided_by="human-admin",
        decided_role="admin", now=rejected["requested_at"] + 100,
    )["status"] == "rejected"
    assert store.consume(rejected["request_id"], **binding(), now=rejected["requested_at"] + 101)["status"] == "rejected"


def test_postgres_store_serializes_concurrent_single_use_consumption(store):
    request = create_request(store)
    service = decide_as_admin(store)
    assert service.decide(request["request_id"], decision="approve")["status"] == "approved"
    def consume(_):
        return store.consume(request["request_id"], **binding(), now=request["requested_at"] + 101)
    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(consume, range(8)))
    assert sum(result["ok"] for result in outcomes) == 1
    assert store.get_request(request["request_id"])["status"] == "consumed"


def test_postgres_store_list_does_not_expose_digest_material(store):
    create_request(store)
    rows = store.list_requests(status="pending", limit=10)
    assert len(rows) == 1
    assert "arguments_digest" not in rows[0]
    assert "definition_digest" not in rows[0]
    with pytest.raises(ValueError):
        store.list_requests(status="not-a-status")


def test_postgres_skill_admin_inbox_and_decision_use_authenticated_facade(store):
    request = create_request(store)
    service = AuthenticatedApprovalService(
        store,
        principal_provider=lambda: {
            "authenticated": True, "subject": "github:approved-admin", "role": "admin",
        },
    )
    inbox = list_portable_skill_approvals(store, limit=10)
    assert any(row["request_id"] == request["request_id"] for row in inbox)
    assert all("arguments_digest" not in row for row in inbox)
    result = decide_portable_skill_approval(
        service, request["request_id"], decision="approve", reason="reviewed in Actions"
    )
    assert result["status"] == "approved"
    assert store.get_request(request["request_id"])["decided_by"] == "github:approved-admin"


def test_postgres_exact_lookup_reuses_only_live_matching_request(store):
    request = create_request(store)
    lookup = binding()
    assert store.find_pending_request(**lookup) == request["request_id"]
    assert store.find_approved_request(**lookup) is None

    changed = dict(lookup)
    changed["arguments"] = {"skill_name": "changed", "sha256": "b" * 64}
    assert store.find_pending_request(**changed) is None
    assert store.find_pending_request(**{**lookup, "actor_id": "another-worker"}) is None

    assert decide_as_admin(store).decide(
        request["request_id"], decision="approve"
    )["status"] == "approved"
    assert store.find_pending_request(**lookup) is None
    assert store.find_approved_request(**lookup) == request["request_id"]

    assert store.consume(request["request_id"], **lookup)["status"] == "consumed"
    assert store.find_approved_request(**lookup) is None


def test_postgres_pending_intent_creation_is_serialized_across_workers(store):
    kwargs = {
        "tool_name": "skill.portable.activate",
        "actor_role": "admin",
        "requested_by": "worker:portable-skill",
        "arguments": {"skill_name": "safe-research", "sha256": "a" * 64},
        "definition": {
            "name": "skill.portable.activate", "version": 1,
            "activation_mode": "instruction_context_only",
            "tool_grants": [], "network_access": False, "code_execution": False,
        },
        "ttl_seconds": 300,
    }
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: store.get_or_create_pending_request(**kwargs), range(16)))
    assert len({item["request_id"] for item in results}) == 1
    assert sum(item["created"] for item in results) == 1
