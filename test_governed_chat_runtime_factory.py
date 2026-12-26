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
