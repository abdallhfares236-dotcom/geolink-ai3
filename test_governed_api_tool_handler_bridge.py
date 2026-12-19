import pytest

from safe_api_executor import (
    ApiExecutionDenied, ApprovedApiOperation, SafeApiExecutor,
    attach_reviewed_api_handler,
)
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


class ApprovalStore:
    def __init__(self):
        self.consumed = []
    def create_request(self, *args, **kwargs):
        return {"ok": True}
    def consume(self, *args, **kwargs):
        self.consumed.append((args, kwargs))
        return {"ok": True}


def test_api_executor_runs_only_after_tool_runtime_consumes_durable_approval():
    captured = {}
    approvals = ApprovalStore()
    operation = ApprovedApiOperation(
        operation_id="inventory.create",
        base_url="https://api.example.com/v1",
        method="POST",
        path_template="/items",
        allowed_hosts=("api.example.com",),
        body_allowed=True,
        requires_approval=True,
        idempotent=False,
    )
    executor = SafeApiExecutor(
        credential_resolver=None,
        authorization_check=lambda op, role, actor: role == "coder" and actor == "trusted-session",
        approval_verifier=lambda *args: False,
        dns_resolver=lambda host, port: ("93.184.216.34",),
        transport=lambda **kwargs: (captured.update(kwargs) or {"status": 201, "body": b'{"created":true}'}),
    )
    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="inventory.create", description="Create inventory item",
        input_schema={"type": "object", "properties": {"body": {
                          "type": "object", "properties": {"name": {"type": "string"}},
                          "required": ["name"], "additionalProperties": False}},
                      "required": ["body"], "additionalProperties": False},
        permission="propose_change", requires_approval=True, idempotent=False,
    ))
    attach_reviewed_api_handler(registry, executor, operation)
    runtime = ToolExecutionEngine(registry, mode="live", approval_store=approvals)

    result = runtime.execute(
        "inventory.create", {"body": {"name": "sample"}},
        actor_role="coder", actor_id="trusted-session",
        approval_request_id="approval-123",
    )

    assert result["ok"] is True, result
    assert result["status"] == "completed"
    assert result["result"]["http_status"] == 201
    assert approvals.consumed
    assert captured["method"] == "POST"


def test_api_executor_rejects_direct_handler_invocation_without_runtime_context():
    operation = ApprovedApiOperation(
        operation_id="inventory.lookup", base_url="https://api.example.com",
        method="GET", path_template="/items/{id}", allowed_hosts=("api.example.com",),
        path_parameters=("id",), requires_approval=False, idempotent=True,
    )
    executor = SafeApiExecutor(
        credential_resolver=None, authorization_check=lambda *args: True,
        approval_verifier=lambda *args: True,
        dns_resolver=lambda host, port: ("93.184.216.34",),
        transport=lambda **kwargs: {"status": 200, "body": b'{}'},
    )
    with pytest.raises(ApiExecutionDenied, match="governed tool context"):
        executor.execute(operation, {"path_id": "1"}, actor_role="researcher",
                         actor_id="actor", governed_context=object())
    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="inventory.lookup", description="Read inventory item",
        input_schema={"type": "object", "properties": {"path_id": {"type": "string"}},
                      "required": ["path_id"], "additionalProperties": False},
        permission="read", requires_approval=False, idempotent=True,
    ))
    attach_reviewed_api_handler(registry, executor, operation)
    handler = registry.get("inventory.lookup").handler
    with pytest.raises(ApiExecutionDenied, match="governed tool context"):
        handler(path_id="1")


def test_api_tool_handler_must_match_registered_governance_contract():
    operation = ApprovedApiOperation(
        operation_id="inventory.create", base_url="https://api.example.com",
        method="POST", path_template="/items", allowed_hosts=("api.example.com",),
        requires_approval=True, idempotent=False,
    )
    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="inventory.create", description="Wrong policy",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        permission="execute_safe", requires_approval=False, idempotent=False,
    ))
    executor = SafeApiExecutor(credential_resolver=None, authorization_check=lambda *args: True,
        approval_verifier=lambda *args: True, dns_resolver=lambda *args: ("93.184.216.34",),
        transport=lambda **kwargs: {"status": 200, "body": b'{}'})
    with pytest.raises(ApiExecutionDenied, match="governance contract"):
        attach_reviewed_api_handler(registry, executor, operation)
