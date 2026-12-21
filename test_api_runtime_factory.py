import json
import pytest

from api_runtime_factory import EnvironmentSecretResolver, bind_reviewed_api_operations
from safe_api_executor import ApiExecutionDenied, ApprovedApiOperation
from tool_runtime import ToolDefinition, ToolRegistry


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
