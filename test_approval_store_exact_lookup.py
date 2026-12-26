from __future__ import annotations

import pytest

from approval_store import ApprovalStore


def _request(store, *, now=1000.0, requested_by="agent-chat-1", arguments=None, definition=None):
    return store.create_request(
        tool_name="files.write",
        actor_role="coder",
        requested_by=requested_by,
        arguments=arguments or {"path": "notes.txt", "content": "approved"},
        definition=definition or {
            "name": "files.write",
            "permission": "propose_change",
            "requires_approval": True,
            "idempotent": False,
            "input_schema": {"type": "object"},
        },
        ttl_seconds=60,
        now=now,
    )


def _lookup(*, actor_id="agent-chat-1", arguments=None, definition=None):
    return {
        "tool_name": "files.write",
        "actor_role": "coder",
        "actor_id": actor_id,
        "arguments": arguments or {"path": "notes.txt", "content": "approved"},
        "definition": definition or {
            "name": "files.write",
            "permission": "propose_change",
            "requires_approval": True,
            "idempotent": False,
            "input_schema": {"type": "object"},
        },
    }


def test_exact_lookup_reuses_only_live_pending_or_approved_request(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    request = _request(store)
    lookup = _lookup()

    assert store.find_pending_request(**lookup, now=1010) == request["request_id"]
    assert store.find_approved_request(**lookup, now=1010) is None
    assert store.find_pending_request(**_lookup(actor_id="other-agent"), now=1010) is None
    assert store.find_pending_request(**_lookup(arguments={"path": "notes.txt", "content": "changed"}), now=1010) is None
    assert store.find_pending_request(**_lookup(definition={"name": "files.write", "permission": "read"}), now=1010) is None
    assert store.find_pending_request(**lookup, now=1060) is None


def test_exact_lookup_returns_approved_request_until_consumed(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    request = _request(store)
    decision = store.decide(
        request["request_id"], decision="approve",
        decided_by="trusted-admin", decided_role="admin", now=1011,
    )
    assert decision["ok"] is True
    lookup = _lookup()

    assert store.find_pending_request(**lookup, now=1010) is None
    assert store.find_approved_request(**lookup, now=1010) == request["request_id"]

    consumed = store.consume(
        request["request_id"], tool_name="files.write", actor_role="coder",
        actor_id="agent-chat-1", arguments=lookup["arguments"],
        definition=lookup["definition"], now=1011,
    )
    assert consumed["ok"] is True
    assert store.find_approved_request(**lookup, now=1012) is None


def test_exact_lookup_rejects_invalid_status_and_untrusted_identity(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.sqlite3"))
    _request(store)
    with pytest.raises(ValueError, match="status"):
        store.find_matching_request(**_lookup(), status="consumed")
    assert store.find_pending_request(**_lookup(actor_id="invalid actor"), now=1010) is None
    assert store.find_pending_request(**_lookup(), now=True) is None
