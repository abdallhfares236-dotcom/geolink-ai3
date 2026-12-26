from api_integration_engine import ApiIntegrationEngine
from governed_chat_runtime_factory import build_governed_chat_tool_runtime


def test_governed_chat_runtime_defaults_to_existing_legacy_mode():
    assert build_governed_chat_tool_runtime(
        api_integration=object(), approval_store=object(), environ={}
    ) is None


def test_governed_chat_runtime_selects_api_runtime_without_legacy_fallback(monkeypatch):
    import api_runtime_factory

    expected = (object(), ["api_handler"], object(), {"bound": ["inventory.lookup"]})
    monkeypatch.setattr(api_runtime_factory, "build_governed_api_runtime", lambda **kwargs: expected)
    result = build_governed_chat_tool_runtime(
        api_integration=object(), approval_store=object(),
        environ={"GEOLINK_ENABLE_GOVERNED_API_TOOLS": "yes"},
    )
    assert result == (expected[0], expected[1], expected[2], {
        "mode": "api", "binding": expected[3],
    })


def test_governed_chat_runtime_selects_math_runtime(monkeypatch):
    import agent_tool_runtime_factory

    expected = (object(), ["math_handler"], object())
    monkeypatch.setattr(agent_tool_runtime_factory, "build_governed_math_runtime", lambda **kwargs: expected)
    result = build_governed_chat_tool_runtime(
        api_integration=object(), approval_store=object(),
        environ={"GEOLINK_ENABLE_GOVERNED_MATH_TOOLS": "1"},
    )
    assert result == (expected[0], expected[1], expected[2], {"mode": "math"})


def test_governed_chat_runtime_unifies_api_and_math_across_repeated_chat_sessions(monkeypatch, tmp_path):
    import api_runtime_factory

    integration = ApiIntegrationEngine(registry_path=tmp_path / "api-contracts.json")
    expected_executor = object()
    expected_audit = object()
    api_tool = object()
    build_calls = []

    def build_api(**kwargs):
        assert kwargs["api_integration"] is integration
        registry = integration.registry
        assert registry.get("describe_numeric_series").handler is not None
        assert registry.get("compute_slope_factor_of_safety").handler is not None
        build_calls.append(True)
        # The real API factory creates a fresh list for each new chat engine.
        return expected_executor, [api_tool], expected_audit, {"bound": ["inventory.lookup"]}

    monkeypatch.setattr(api_runtime_factory, "build_governed_api_runtime", build_api)
    environ = {
        "GEOLINK_ENABLE_GOVERNED_API_TOOLS": "true",
        "GEOLINK_ENABLE_GOVERNED_MATH_TOOLS": "true",
    }

    first = build_governed_chat_tool_runtime(
        api_integration=integration, approval_store=object(), environ=environ,
    )
    second = build_governed_chat_tool_runtime(
        api_integration=integration, approval_store=object(), environ=environ,
    )

    expected_tools = [
        api_tool,
        integration.registry.get("describe_numeric_series").handler,
        integration.registry.get("compute_slope_factor_of_safety").handler,
    ]
    for result in (first, second):
        assert result[0] is expected_executor
        assert result[2] is expected_audit
        assert result[1] == expected_tools
        assert result[3] == {
            "mode": "api+math",
            "binding": {"bound": ["inventory.lookup"]},
        }
    assert len(build_calls) == 2
    assert len(integration.registry.list_tools()) == 2


def test_unified_runtime_executes_math_through_the_shared_governed_executor(monkeypatch, tmp_path):
    import api_runtime_factory
    from tool_audit_store import ToolAuditStore
    from tool_runtime import ToolExecutionEngine

    integration = ApiIntegrationEngine(registry_path=tmp_path / "api-contracts.json")

    class ApprovalStore:
        def create_request(self, **kwargs):
            raise AssertionError("pure math operation must not request approval")

        def consume(self, request_id, **kwargs):
            raise AssertionError("pure math operation must not consume approval")

    approval_store = ApprovalStore()
    audit = ToolAuditStore(str(tmp_path / "unified-audit.sqlite3"))

    def build_api(**kwargs):
        assert kwargs["api_integration"] is integration
        executor = ToolExecutionEngine(
            registry=integration.registry,
            mode="live",
            approval_store=approval_store,
            audit_store=audit,
        )
        return executor, [], audit, {"bound": []}

    monkeypatch.setattr(api_runtime_factory, "build_governed_api_runtime", build_api)
    executor, exposed_tools, selected_audit, metadata = build_governed_chat_tool_runtime(
        api_integration=integration,
        approval_store=approval_store,
        environ={
            "GEOLINK_ENABLE_GOVERNED_API_TOOLS": "true",
            "GEOLINK_ENABLE_GOVERNED_MATH_TOOLS": "true",
        },
    )

    outcome = executor.execute(
        tool_name="describe_numeric_series",
        arguments={"values": [2, 4, 6]},
        actor_role="general",
        actor_id="authenticated-chat-actor",
    )

    assert outcome["ok"] is True
    assert outcome["status"] == "completed"
    assert outcome["result"]["mean"] == 4.0
    assert selected_audit is audit
    assert metadata["mode"] == "api+math"
    assert len(exposed_tools) == 2
    assert [event["status"] for event in audit.list_events(limit=5)][:2] == [
        "completed", "started"
    ]
