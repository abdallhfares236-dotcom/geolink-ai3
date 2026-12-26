from agent_tool_runtime_factory import (
    build_governed_math_runtime,
    register_governed_math_tools,
)
from tool_runtime import ToolDefinition, ToolRegistry


class _ApprovalStore:
    def create_request(self, **kwargs):
        raise AssertionError("pure math tools must not request approval")

    def consume(self, request_id, **kwargs):
        raise AssertionError("pure math tools must not consume approval")


def test_governed_math_registration_is_idempotent_for_the_same_shared_registry():
    registry = ToolRegistry()
    first = register_governed_math_tools(registry)
    second = register_governed_math_tools(registry)

    assert second == first
    assert registry.get("describe_numeric_series").handler is first[0]
    assert registry.get("compute_slope_factor_of_safety").handler is first[1]
    assert len(registry.list_tools()) == 2


def test_governed_math_registration_rejects_conflicting_existing_contract():
    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="describe_numeric_series",
        description="unreviewed conflicting definition",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        permission="execute_safe",
        requires_approval=False,
        idempotent=True,
    ))

    import pytest
    with pytest.raises(ValueError, match="conflicts with governed math tool"):
        register_governed_math_tools(registry)


def test_governed_math_runtime_executes_only_explicit_pure_tools_and_persists_audit(tmp_path):
    runtime, tools, audit = build_governed_math_runtime(
        approval_store=_ApprovalStore(),
        audit_store_path=str(tmp_path / "tool-audit.sqlite3"),
    )
    assert {tool.__name__ for tool in tools} == {
        "describe_numeric_series",
        "compute_slope_factor_of_safety",
    }

    result = runtime.execute(
        tool_name="describe_numeric_series",
        arguments={"values": [1, 2, 3]},
        actor_role="general",
        actor_id="oidc-subject-1",
    )
    assert result["ok"] is True
    assert result["status"] == "completed"
    assert result["result"]["mean"] == 2.0
    events = audit.list_events(limit=10)
    assert [event["status"] for event in events][:2] == ["completed", "started"]


def test_governed_math_runtime_rejects_unregistered_side_effecting_tools(tmp_path):
    runtime, _tools, audit = build_governed_math_runtime(
        approval_store=_ApprovalStore(),
        audit_store_path=str(tmp_path / "tool-audit.sqlite3"),
    )
    result = runtime.execute(
        tool_name="call_rest_api",
        arguments={"url": "https://example.com"},
        actor_role="general",
        actor_id="oidc-subject-1",
    )
    assert result["ok"] is False
    assert result["status"] == "denied"
    assert audit.list_events(limit=1)[0]["status"] == "denied"


def test_governed_runtime_propagates_handler_level_validation_failure(tmp_path):
    runtime, _tools, audit = build_governed_math_runtime(
        approval_store=_ApprovalStore(),
        audit_store_path=str(tmp_path / "tool-audit.sqlite3"),
    )
    result = runtime.execute(
        tool_name="describe_numeric_series",
        arguments={"values": []},
        actor_role="general",
        actor_id="oidc-subject-1",
    )
    assert result["ok"] is False
    assert result["status"] == "handler_rejected"
    assert audit.list_events(limit=1)[0]["status"] == "handler_rejected"
