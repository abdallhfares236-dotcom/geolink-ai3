import json
import pytest

from api_integration_engine import ApiIntegrationEngine, OpenAPIDiscoveryError
from tool_runtime import ToolDefinition


def valid_spec():
    return {
        "openapi": "3.1.0",
        "info": {"title": "Example API", "version": "1.0.0"},
        "servers": [{"url": "https://api.example.com/v1"}],
        "paths": {
            "/items/{item_id}": {
                "parameters": [
                    {"name": "item_id", "in": "path", "required": True,
                     "schema": {"type": "string"}}
                ],
                "get": {
                    "operationId": "getItem",
                    "summary": "Read one item",
                    "responses": {"200": {"description": "ok"}}
                },
                "delete": {
                    "operationId": "deleteItem",
                    "responses": {"204": {"description": "deleted"}}
                }
            }
        }
    }


def test_openapi_preview_registers_contracts_without_live_handlers():
    engine = ApiIntegrationEngine()
    result = engine.preview_and_register(valid_spec())
    assert result["ok"] is True
    assert result["operation_count"] == 2
    assert result["executable"] is False
    get_tool = engine.registry.get("getitem")
    delete_tool = engine.registry.get("deleteitem")
    assert get_tool is not None and get_tool.handler is None
    assert get_tool.definition.permission == "read"
    assert get_tool.definition.requires_approval is False
    assert delete_tool is not None and delete_tool.handler is None
    assert delete_tool.definition.permission == "propose_change"
    assert delete_tool.definition.requires_approval is True


def test_openapi_preview_is_idempotent_for_identical_spec():
    engine = ApiIntegrationEngine()
    first = engine.preview_and_register(valid_spec())
    second = engine.preview_and_register(valid_spec())
    assert first["registered_tools"] == second["registered_tools"]
    assert len(engine.registry.list_tools()) == 2


def test_openapi_rejects_non_https_remote_server():
    spec = valid_spec()
    spec["servers"] = [{"url": "http://api.example.com"}]
    with pytest.raises(OpenAPIDiscoveryError):
        ApiIntegrationEngine().preview_and_register(spec)


def test_openapi_allows_loopback_http_for_local_development():
    spec = valid_spec()
    spec["servers"] = [{"url": "http://127.0.0.1:8080"}]
    assert ApiIntegrationEngine().preview_and_register(spec)["ok"] is True


def test_openapi_rejects_ip_literal_server_targets():
    blocked = (
        "https://127.0.0.1",
        "https://10.0.0.8",
        "https://169.254.169.254",
        "https://192.168.1.10",
        "https://[::1]",
        "https://[fd00::1]",
        "http://10.0.0.8",
    )
    for url in blocked:
        spec = valid_spec()
        spec["servers"] = [{"url": url}]
        engine = ApiIntegrationEngine()
        with pytest.raises(OpenAPIDiscoveryError, match="IP literals"):
            engine.preview_and_register(spec)
        assert engine.registry.list_tools() == []


@pytest.mark.parametrize("host", [
    "localhost",
    "metadata.internal",
    "service.local",
    "api.home.arpa",
    "node.localhost",
])
def test_openapi_rejects_local_or_internal_dns_server_targets(host):
    spec = valid_spec()
    spec["servers"] = [{"url": f"https://{host}"}]
    with pytest.raises(OpenAPIDiscoveryError):
        ApiIntegrationEngine().preview_and_register(spec)


def test_openapi_rejects_external_references():
    spec = valid_spec()
    spec["paths"]["/items/{item_id}"]["get"] = {
        "operationId": "getItems",
        "parameters": [{"$ref": "https://evil.example/parameter.json"}],
        "responses": {"200": {"description": "ok"}}
    }
    with pytest.raises(OpenAPIDiscoveryError):
        ApiIntegrationEngine().preview_and_register(spec)


def test_openapi_rejects_composed_schemas_instead_of_weakening_validation():
    spec = valid_spec()
    spec["paths"]["/items/{item_id}"]["post"] = {
        "operationId": "createItem",
        "requestBody": {
            "required": True,
            "content": {"application/json": {
                "schema": {"oneOf": [{"type": "string"}, {"type": "number"}]}
            }}
        }
    }
    with pytest.raises(OpenAPIDiscoveryError):
        ApiIntegrationEngine().preview_and_register(spec)


def test_openapi_registration_preflights_conflicts_without_partial_writes():
    engine = ApiIntegrationEngine()
    engine.registry.register(ToolDefinition(
        name="deleteitem", description="pre-existing conflicting tool",
        input_schema={"type": "object", "properties": {}},
        permission="read",
    ))
    with pytest.raises(OpenAPIDiscoveryError):
        engine.preview_and_register(valid_spec())
    assert engine.registry.get("getitem") is None
    assert engine.registry.get("deleteitem").definition.description == "pre-existing conflicting tool"



def test_openapi_rejects_insecure_operation_level_server_override():
    spec = valid_spec()
    spec["paths"]["/items/{item_id}"]["get"]["servers"] = [
        {"url": "http://api.example.com"}
    ]
    with pytest.raises(OpenAPIDiscoveryError):
        ApiIntegrationEngine().preview_and_register(spec)


def test_openapi_requires_path_parameters_to_be_required():
    spec = valid_spec()
    spec["paths"]["/items/{item_id}"]["parameters"][0]["required"] = False
    with pytest.raises(OpenAPIDiscoveryError):
        ApiIntegrationEngine().preview_and_register(spec)



def test_openapi_rejects_unbound_global_authentication_requirements():
    spec = valid_spec()
    spec["security"] = [{"BearerAuth": []}]
    with pytest.raises(OpenAPIDiscoveryError, match="secret-store adapter"):
        ApiIntegrationEngine().preview_and_register(spec)


def test_openapi_rejects_operation_level_authentication_requirements():
    spec = valid_spec()
    spec["paths"]["/items/{item_id}"]["get"]["security"] = [{"ApiKey": []}]
    with pytest.raises(OpenAPIDiscoveryError, match="secret-store adapter"):
        ApiIntegrationEngine().preview_and_register(spec)


def test_openapi_rejects_credentials_as_plain_header_arguments():
    spec = valid_spec()
    spec["paths"]["/items/{item_id}"]["get"]["parameters"] = [{
        "name": "Authorization", "in": "header", "required": True,
        "schema": {"type": "string"}
    }]
    with pytest.raises(OpenAPIDiscoveryError, match="secret store"):
        ApiIntegrationEngine().preview_and_register(spec)


def test_openapi_rejects_invalid_server_port_and_url_credentials():
    for url in ("https://user:pass@api.example.com", "https://api.example.com:99999"):
        spec = valid_spec()
        spec["servers"] = [{"url": url}]
        with pytest.raises((OpenAPIDiscoveryError, ValueError)):
            ApiIntegrationEngine().preview_and_register(spec)


def test_openapi_rejects_duplicate_operation_parameter_keys():
    spec = valid_spec()
    spec["paths"]["/items/{item_id}"]["get"]["parameters"] = [
        {"name": "item_id", "in": "path", "required": True, "schema": {"type": "string"}},
        {"name": "item_id", "in": "path", "required": True, "schema": {"type": "string"}}
    ]
    with pytest.raises(OpenAPIDiscoveryError, match="duplicate parameter"):
        ApiIntegrationEngine().preview_and_register(spec)


def test_openapi_rejects_mismatched_path_placeholders():
    spec = valid_spec()
    spec["paths"]["/items/{item_id}"]["parameters"] = [
        {"name": "other_id", "in": "path", "required": True, "schema": {"type": "string"}}
    ]
    with pytest.raises(OpenAPIDiscoveryError, match="template variables"):
        ApiIntegrationEngine().preview_and_register(spec)


def test_openapi_rejects_oversized_document_before_registration():
    spec = valid_spec()
    spec["paths"]["/items/{item_id}"]["get"]["description"] = "x" * (513 * 1024)
    engine = ApiIntegrationEngine()
    with pytest.raises(OpenAPIDiscoveryError, match="512 KiB"):
        engine.preview_and_register(spec)
    assert engine.registry.list_tools() == []


def test_api_contracts_survive_engine_restart(tmp_path):
    registry_path = tmp_path / "state" / "api_tools.json"
    first = ApiIntegrationEngine(registry_path=registry_path)
    first.preview_and_register(valid_spec())
    assert registry_path.exists()

    second = ApiIntegrationEngine(registry_path=registry_path)
    restored = second.registry.list_tools()
    assert {item["name"] for item in restored} == {"getitem", "deleteitem"}
    delete_tool = second.registry.get("deleteitem")
    assert delete_tool is not None
    assert delete_tool.handler is None
    assert delete_tool.definition.requires_approval is True


def test_api_contract_registry_rejects_corrupt_persisted_state(tmp_path):
    registry_path = tmp_path / "api_tools.json"
    registry_path.write_text('{"version": 99, "tools": []}', encoding="utf-8")
    with pytest.raises(OpenAPIDiscoveryError, match="version is unsupported"):
        ApiIntegrationEngine(registry_path=registry_path)


def test_api_contract_registry_load_rejects_invalid_tool_contract(tmp_path):
    registry_path = tmp_path / "api_tools.json"
    registry_path.write_text(
        '{"version": 1, "tools": [{"name": "bad name", "description": "x", '
        '"permission": "read", "requires_approval": false, "idempotent": true, '
        '"input_schema": {"type": "object", "properties": {}}}]}',
        encoding="utf-8",
    )
    with pytest.raises(OpenAPIDiscoveryError, match="invalid tool contract"):
        ApiIntegrationEngine(registry_path=registry_path)


@pytest.mark.parametrize("location", ["query", "header"])
def test_openapi_rejects_credential_like_parameters_in_every_location(location):
    spec = valid_spec()
    spec["paths"]["/items/{item_id}"]["get"].setdefault("parameters", []).append({
        "name": "api_token", "in": location, "required": False,
        "schema": {"type": "string"}
    })
    with pytest.raises(OpenAPIDiscoveryError, match="credential-like parameters"):
        ApiIntegrationEngine().preview_and_register(spec)


def test_openapi_rejects_credential_like_nested_request_body_properties():
    spec = valid_spec()
    spec["paths"]["/items/{item_id}"]["post"] = {
        "operationId": "updateItem",
        "requestBody": {
            "required": True,
            "content": {"application/json": {
                "schema": {"type": "object", "properties": {
                    "profile": {"type": "object", "properties": {
                        "password": {"type": "string"}
                    }}
                }}
            }}
        },
        "responses": {"200": {"description": "ok"}}
    }
    with pytest.raises(OpenAPIDiscoveryError, match="credential-like schema fields"):
        ApiIntegrationEngine().preview_and_register(spec)


def test_shared_registry_persists_only_discovered_api_contracts(tmp_path):
    from tool_runtime import ToolDefinition, ToolRegistry
    from api_integration_engine import ApiIntegrationEngine

    path = tmp_path / "api_contracts.json"
    shared = ToolRegistry()
    shared.register(ToolDefinition(
        name="builtin.safe", description="Built in",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        permission="execute_safe", requires_approval=False, idempotent=True,
    ))
    engine = ApiIntegrationEngine(registry=shared, registry_path=path)
    engine.preview_and_register({
        "openapi": "3.0.3",
        "paths": {"/items/{item_id}": {"get": {
            "operationId": "inventory_lookup",
            "parameters": [{"name": "item_id", "in": "path", "required": True,
                            "schema": {"type": "string"}}],
            "responses": {"200": {"description": "ok"}},
        }}},
    })
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert [item["name"] for item in payload["tools"]] == ["inventory_lookup"]

    restarted = ToolRegistry()
    restarted.register(ToolDefinition(
        name="builtin.safe", description="Built in",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        permission="execute_safe", requires_approval=False, idempotent=True,
    ))
    restored = ApiIntegrationEngine(registry=restarted, registry_path=path)
    assert restarted.get("builtin.safe") is not None
    assert restarted.get("inventory_lookup") is not None


def test_shared_registry_list_tools_excludes_builtin_tools(tmp_path):
    from api_integration_engine import ApiIntegrationEngine
    from tool_runtime import ToolDefinition, ToolRegistry
    registry = ToolRegistry()
    registry.register(ToolDefinition(
        name="builtin.safe", description="Built in",
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        permission="execute_safe", requires_approval=False, idempotent=True,
    ))
    engine = ApiIntegrationEngine(registry=registry, registry_path=tmp_path / "api.json")
    engine.preview_and_register({
        "openapi": "3.0.3",
        "paths": {"/items": {"get": {
            "operationId": "inventory_list",
            "responses": {"200": {"description": "ok"}},
        }}},
    })
    assert [item["name"] for item in engine.list_tools()] == ["inventory_list"]
