import pytest

from api_integration_engine import ApiIntegrationEngine, OpenAPIDiscoveryError
from conversation_router import classify_request, parse_chat_command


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


def test_openapi_rejects_external_references():
    spec = valid_spec()
    spec["paths"]["/items"]["get"] = {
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
    engine.preview_and_register(valid_spec())
    conflicting = valid_spec()
    conflicting["paths"]["/new"] = {
        "get": {"operationId": "newItem", "summary": "new",
                "responses": {"200": {"description": "ok"}}},
        "delete": {"operationId": "getItem", "summary": "conflict",
                   "responses": {"204": {"description": "ok"}}}
    }
    with pytest.raises(OpenAPIDiscoveryError):
        engine.preview_and_register(conflicting)
    assert engine.registry.get("newitem") is None


def test_openapi_chat_commands_are_local_and_preserve_json():
    command = '/openapi-preview || {"openapi": "3.1.0"}'
    assert parse_chat_command(command) == ("openapi-preview", '{"openapi": "3.1.0"}')
    assert classify_request("/api-tools").lane == "command"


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
