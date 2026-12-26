import json
import inspect
import pytest

from api_runtime_factory import (EnvironmentSecretResolver, bind_reviewed_api_operations, build_governed_api_runtime, _attach_schema_signature)
from safe_api_executor import ApiExecutionDenied, ApprovedApiOperation
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry
from api_integration_engine import ApiIntegrationEngine


def reviewed_binding():
    return {
        "operation_id": "inventory.lookup",
        "base_url": "https://api.example.com/v1",
        "method": "GET",
        "path_template": "/items/{item_id}",
        "allowed_hosts": ["api.example.com"],
        "path_parameters": ["item_id"],
        "query_parameters": [],
        "header_parameters": [],
        "requires_approval": False,
        "idempotent": True,
        "secret_ref": "inventory/read",
        "credential_header": "Authorization",
    }


def contract():
    return ToolDefinition(
        name="inventory.lookup", description="Look up an inventory item",
        input_schema={"type": "object", "properties": {
            "path_item_id": {"type": "string", "maxLength": 100}},
            "required": ["path_item_id"], "additionalProperties": False},
        permission="read", requires_approval=False, idempotent=True,
    )


def test_secret_resolver_maps_opaque_ref_to_deployment_secret_without_echoing_value():
    resolver = EnvironmentSecretResolver({
        "GEOLINK_SECRET_BINDINGS_JSON": json.dumps({"inventory/read": "INVENTORY_API_TOKEN"}),
        "INVENTORY_API_TOKEN": "sensitive-token-value",
    })
    assert resolver("inventory/read") == "sensitive-token-value"
    with pytest.raises(ApiExecutionDenied, match="not bound"):
        resolver("unknown/ref")


def test_reviewed_api_binding_attaches_only_after_contract_discovery():
    registry = ToolRegistry()
    registry.register(contract())
    tools = []
    env = {
        "GEOLINK_REVIEWED_API_BINDINGS_JSON": json.dumps([reviewed_binding()]),
        "GEOLINK_SECRET_BINDINGS_JSON": json.dumps({"inventory/read": "INVENTORY_API_TOKEN"}),
        "INVENTORY_API_TOKEN": "test-token",
    }
    result = bind_reviewed_api_operations(registry, tools, env)
    assert result == {"bound": ["inventory.lookup"], "pending_contracts": []}
    assert len(tools) == 1
    assert registry.get("inventory.lookup").handler is tools[0]
    assert tools[0].__geolink_api_operation_id__ == "inventory.lookup"


def test_reviewed_api_binding_waits_for_openapi_contract_instead_of_creating_one():
    registry = ToolRegistry()
    tools = []
    env = {"GEOLINK_REVIEWED_API_BINDINGS_JSON": json.dumps([reviewed_binding()])}
    result = bind_reviewed_api_operations(registry, tools, env)
    assert result == {"bound": [], "pending_contracts": ["inventory.lookup"]}
    assert registry.get("inventory.lookup") is None
    assert tools == []


def test_reviewed_api_binding_rejects_permission_or_approval_mismatch():
    registry = ToolRegistry()
    wrong = contract()
    registry.register(ToolDefinition(
        name=wrong.name, description=wrong.description, input_schema={
            "type": "object", "properties": {"path_item_id": {"type": "string"}},
            "required": ["path_item_id"], "additionalProperties": False},
        permission="propose_change", requires_approval=True, idempotent=True,
    ))
    with pytest.raises(ApiExecutionDenied, match="governance contract"):
        bind_reviewed_api_operations(registry, [], {
            "GEOLINK_REVIEWED_API_BINDINGS_JSON": json.dumps([reviewed_binding()])
        })


def test_reviewed_api_binding_rejects_unknown_configuration_fields():
    registry = ToolRegistry()
    env = {"GEOLINK_REVIEWED_API_BINDINGS_JSON": json.dumps([{**reviewed_binding(), "token": "do-not-accept"}])}
    with pytest.raises(ValueError, match="unknown fields"):
        bind_reviewed_api_operations(registry, [], env)


def test_reviewed_handler_signature_matches_discovered_schema():
    registry = ToolRegistry()
    registry.register(contract())
    tools = []
    bind_reviewed_api_operations(registry, tools, {
        "GEOLINK_REVIEWED_API_BINDINGS_JSON": json.dumps([reviewed_binding()])
    })
    signature = inspect.signature(tools[0])
    assert list(signature.parameters) == ["path_item_id"]
    assert signature.parameters["path_item_id"].annotation is str
    assert signature.parameters["path_item_id"].default is inspect.Parameter.empty


def test_governed_api_runtime_uses_discovered_registry_and_durable_controls():
    registry = ToolRegistry()
    integration = ApiIntegrationEngine(registry=registry)
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Inventory", "version": "1"},
        "servers": [{"url": "https://api.example.com"}],
        "paths": {
            "/items/{item_id}": {
                "get": {
                    "operationId": "inventory.lookup",
                    "parameters": [{
                        "name": "item_id", "in": "path", "required": True,
                        "schema": {"type": "string"},
                    }],
                }
            }
        },
    }
    integration.preview_and_register(spec)

    class ApprovalStore:
        def create_request(self, **kwargs):
            return {"request_id": "created"}
        def get_or_create_pending_request(self, **kwargs):
            return {"request_id": "pending", "created": True}
        def find_approved_request(self, **kwargs):
            return None
        def consume(self, *args, **kwargs):
            return {"ok": False, "status": "not_approved"}

    class AuditStore:
        def __init__(self):
            self.events = []
        def record(self, event):
            self.events.append(dict(event))

    audit = AuditStore()
    executor, tools, selected_audit, binding = build_governed_api_runtime(
        api_integration=integration, approval_store=ApprovalStore(),
        environ={"GEOLINK_REVIEWED_API_BINDINGS_JSON": json.dumps([reviewed_binding()])},
        audit_store=audit,
    )
    assert isinstance(executor, ToolExecutionEngine)
    assert selected_audit is audit
    assert binding == {"bound": ["inventory.lookup"], "pending_contracts": []}
    assert len(tools) == 1
    assert tools[0] is registry.get("inventory.lookup").handler
    assert list(inspect.signature(tools[0]).parameters) == ["path_item_id"]


def test_schema_signature_orders_required_arguments_before_optional_arguments():
    def handler(**kwargs):
        return kwargs

    _attach_schema_signature(handler, {
        "type": "object",
        "properties": {
            "optional_limit": {"type": "integer"},
            "required_name": {"type": "string"},
        },
        "required": ("required_name",),
    })
    signature = inspect.signature(handler)
    assert list(signature.parameters) == ["required_name", "optional_limit"]
    assert signature.parameters["required_name"].default is inspect.Parameter.empty
    assert signature.parameters["optional_limit"].default is None


def test_governed_write_api_waits_for_exact_approval_before_handler_execution():
    registry = ToolRegistry()
    integration = ApiIntegrationEngine(registry=registry)
    registry.register(ToolDefinition(
        name="inventory.create",
        description="Create an inventory item",
        input_schema={
            "type": "object",
            "properties": {"body": {"type": "object"}},
            "required": ["body"],
            "additionalProperties": False,
        },
        permission="propose_change",
        requires_approval=True,
        idempotent=False,
    ))

    class ApprovalStore:
        def __init__(self):
            self.pending = []
        def create_request(self, **kwargs):
            return {"request_id": "created"}
        def get_or_create_pending_request(self, **kwargs):
            self.pending.append(kwargs)
            return {"request_id": "approval-pending-1", "created": True}
        def find_approved_request(self, **kwargs):
            return None
        def consume(self, *args, **kwargs):
            raise AssertionError("a pending approval must never be consumed")

    class AuditStore:
        def __init__(self):
            self.events = []
        def record(self, event):
            self.events.append(dict(event))

    approval = ApprovalStore()
    audit = AuditStore()
    binding = {
        "operation_id": "inventory.create",
        "base_url": "https://api.example.com/v1",
        "method": "POST",
        "path_template": "/items",
        "allowed_hosts": ["api.example.com"],
        "path_parameters": [],
        "query_parameters": [],
        "header_parameters": [],
        "body_allowed": True,
        "requires_approval": True,
        "idempotent": False,
    }
    executor, tools, _, result = build_governed_api_runtime(
        api_integration=integration, approval_store=approval,
        environ={"GEOLINK_REVIEWED_API_BINDINGS_JSON": json.dumps([binding])},
        audit_store=audit,
    )
    assert result == {"bound": ["inventory.create"], "pending_contracts": []}
    outcome = executor.execute(
        tool_name="inventory.create", arguments={"body": {"name": "test"}},
        actor_role="coder", actor_id="authenticated-chat-actor",
    )
    assert outcome["status"] == "approval_pending"
    assert outcome["approval_request_id"] == "approval-pending-1"
    assert len(approval.pending) == 1
    assert any(event["status"] == "approval_pending" for event in audit.events)
    assert len(tools) == 1


def test_approved_write_api_executes_through_runtime_context_and_audit(monkeypatch):
    from safe_api_executor import SafeApiExecutor

    transport_calls = []

    def fake_transport(**kwargs):
        transport_calls.append(kwargs)
        return {"status": 201, "body": b'{"id":"item-42","created":true}'}

    monkeypatch.setattr(
        SafeApiExecutor, "_resolve_dns",
        staticmethod(lambda host, port: ("93.184.216.34",)),
    )
    monkeypatch.setattr(
        SafeApiExecutor, "_https_transport", staticmethod(fake_transport),
    )

    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="inventory.create",
        description="Create an inventory item",
        input_schema={
            "type": "object",
            "properties": {"body": {"type": "object"}},
            "required": ["body"],
            "additionalProperties": False,
        },
        permission="propose_change",
        requires_approval=True,
        idempotent=False,
    ))
    integration = ApiIntegrationEngine(registry=registry)

    class ApprovalStore:
        def create_request(self, **kwargs):
            return {"request_id": "created"}
        def get_or_create_pending_request(self, **kwargs):
            return {"request_id": "pending", "created": True}
        def find_approved_request(self, **kwargs):
            assert kwargs["actor_id"] == "chat-scoped-actor"
            assert kwargs["tool_name"] == "inventory.create"
            return "approved-request-42"
        def consume(self, request_id, **kwargs):
            assert request_id == "approved-request-42"
            assert kwargs["actor_id"] == "chat-scoped-actor"
            assert kwargs["arguments"] == {"body": {"name": "widget"}}
            return {"ok": True, "status": "consumed"}

    class AuditStore:
        def __init__(self):
            self.events = []
        def record(self, event):
            self.events.append(dict(event))
            return True

    binding = {
        "operation_id": "inventory.create",
        "base_url": "https://api.example.com/v1",
        "method": "POST",
        "path_template": "/items",
        "allowed_hosts": ["api.example.com"],
        "path_parameters": [],
        "query_parameters": [],
        "header_parameters": [],
        "body_allowed": True,
        "requires_approval": True,
        "idempotent": False,
    }
    audit = AuditStore()
    executor, tools, _, result = build_governed_api_runtime(
        api_integration=integration,
        approval_store=ApprovalStore(),
        environ={"GEOLINK_REVIEWED_API_BINDINGS_JSON": json.dumps([binding])},
        audit_store=audit,
    )
    assert result == {"bound": ["inventory.create"], "pending_contracts": []}
    outcome = executor.execute(
        tool_name="inventory.create",
        arguments={"body": {"name": "widget"}},
        actor_role="coder",
        actor_id="chat-scoped-actor",
    )

    assert outcome["ok"] is True
    assert outcome["status"] == "completed"
    assert outcome["result"]["http_status"] == 201
    assert outcome["result"]["result"] == {"id": "item-42", "created": True}
    assert len(transport_calls) == 1
    assert transport_calls[0]["method"] == "POST"
    assert transport_calls[0]["url"] == "https://api.example.com/v1/items"
    assert json.loads(transport_calls[0]["body"]) == {"name": "widget"}
    assert [event["status"] for event in audit.events if event["tool"] == "inventory.create"] == [
        "started", "completed"
    ]


def test_reviewed_read_api_uses_deployment_secret_and_never_requests_approval(monkeypatch):
    from safe_api_executor import SafeApiExecutor

    calls = []
    monkeypatch.setattr(
        SafeApiExecutor, "_resolve_dns",
        staticmethod(lambda host, port: ("93.184.216.34",)),
    )
    monkeypatch.setattr(
        SafeApiExecutor, "_https_transport",
        staticmethod(lambda **kwargs: (
            calls.append(kwargs) or {"status": 200, "body": b'{"available":7}'}
        )),
    )

    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="inventory.lookup",
        description="Read inventory",
        input_schema={
            "type": "object",
            "properties": {"path_item_id": {"type": "string", "maxLength": 100}},
            "required": ["path_item_id"],
            "additionalProperties": False,
        },
        permission="read",
        requires_approval=False,
        idempotent=True,
    ))
    integration = ApiIntegrationEngine(registry=registry)

    class ApprovalStore:
        def create_request(self, **kwargs):
            raise AssertionError("read-only operation must not create approval requests")
        def get_or_create_pending_request(self, **kwargs):
            raise AssertionError("read-only operation must not create approval requests")
        def find_approved_request(self, **kwargs):
            raise AssertionError("read-only operation must not look for approvals")
        def consume(self, *args, **kwargs):
            raise AssertionError("read-only operation must not consume approvals")

    class AuditStore:
        def record(self, event):
            return True

    binding = {
        "operation_id": "inventory.lookup",
        "base_url": "https://api.example.com/v1",
        "method": "GET",
        "path_template": "/items/{item_id}",
        "allowed_hosts": ["api.example.com"],
        "path_parameters": ["item_id"],
        "query_parameters": [],
        "header_parameters": [],
        "requires_approval": False,
        "idempotent": True,
        "secret_ref": "inventory/read",
        "credential_header": "Authorization",
    }
    env = {
        "GEOLINK_REVIEWED_API_BINDINGS_JSON": json.dumps([binding]),
        "GEOLINK_SECRET_BINDINGS_JSON": json.dumps({"inventory/read": "INVENTORY_API_TOKEN"}),
        "INVENTORY_API_TOKEN": "test-secret-token",
    }
    executor, tools, _, _ = build_governed_api_runtime(
        api_integration=integration,
        approval_store=ApprovalStore(),
        environ=env,
        audit_store=AuditStore(),
    )
    outcome = executor.execute(
        tool_name="inventory.lookup",
        arguments={"path_item_id": "item-42"},
        actor_role="researcher",
        actor_id="chat-scoped-researcher",
    )
    assert outcome["ok"] is True
    assert outcome["result"]["result"] == {"available": 7}
    assert len(calls) == 1
    assert calls[0]["url"] == "https://api.example.com/v1/items/item-42"
    assert calls[0]["headers"]["Authorization"] == "test-secret-token"


def test_existing_reviewed_api_handler_is_reexposed_to_each_new_chat_tool_list():
    registry = ToolRegistry()
    registry.register(contract())
    env = {"GEOLINK_REVIEWED_API_BINDINGS_JSON": json.dumps([reviewed_binding()])}

    first_chat_tools = []
    first_result = bind_reviewed_api_operations(registry, first_chat_tools, env)
    handler = registry.get("inventory.lookup").handler
    assert first_result == {"bound": ["inventory.lookup"], "pending_contracts": []}
    assert first_chat_tools == [handler]

    # A new chat gets a fresh exposed-tool list but shares the persistent
    # process-level registry and its already attached reviewed handler.
    second_chat_tools = []
    second_result = bind_reviewed_api_operations(registry, second_chat_tools, env)
    assert second_result == {"bound": ["inventory.lookup"], "pending_contracts": []}
    assert second_chat_tools == [handler]
