import json

from api_chat_commands import handle_api_chat_command
from api_integration_engine import ApiIntegrationEngine


def spec():
    return {
        "openapi": "3.1.0",
        "info": {"title": "Inventory", "version": "1.0"},
        "servers": [{"url": "https://inventory.example.com/v1"}],
        "paths": {
            "/items/{item_id}": {
                "parameters": [{"name": "item_id", "in": "path", "required": True, "schema": {"type": "string"}}],
                "get": {"operationId": "inventoryLookup", "summary": "Look up an item", "responses": {"200": {"description": "ok"}}},
                "delete": {"operationId": "inventoryDelete", "summary": "Delete an item", "responses": {"204": {"description": "ok"}}},
            }
        },
    }


def test_openapi_chat_command_registers_declarative_contracts_only(tmp_path):
    engine = ApiIntegrationEngine(registry_path=tmp_path / "api-tools.json")
    reply = handle_api_chat_command("/openapi-preview || " + json.dumps(spec()), engine)
    assert "اكتشاف OpenAPI ناجح" in reply
    assert "لم تُنشأ موصلات HTTP حية" in reply
    assert engine.registry.get("inventorylookup").handler is None
    assert engine.registry.get("inventorydelete").handler is None


def test_api_tools_command_lists_only_discovered_contracts(tmp_path):
    engine = ApiIntegrationEngine(registry_path=tmp_path / "api-tools.json")
    engine.preview_and_register(spec())
    reply = handle_api_chat_command("/api-tools", engine)
    assert "`inventorylookup`" in reply
    assert "`inventorydelete`" in reply
    assert "لا تنفذ اتصالات HTTP" in reply


def test_openapi_chat_command_rejects_oversized_spec_without_registering(tmp_path):
    engine = ApiIntegrationEngine(registry_path=tmp_path / "api-tools.json")
    reply = handle_api_chat_command("/openapi-preview " + json.dumps({"openapi": "3.1.0", "padding": "x" * (512 * 1024)}), engine)
    assert "تجاوزت الحد الأقصى" in reply
    assert engine.list_tools() == []


def test_unrelated_chat_prompts_are_not_intercepted():
    engine = ApiIntegrationEngine()
    assert handle_api_chat_command("كيف حال المؤسسة؟", engine) is None
    assert handle_api_chat_command("/goal build", engine) is None


def test_invalid_openapi_json_fails_closed():
    engine = ApiIntegrationEngine()
    reply = handle_api_chat_command("/openapi-preview || {bad json", engine)
    assert "رُفضت مواصفة OpenAPI" in reply
    assert engine.list_tools() == []
