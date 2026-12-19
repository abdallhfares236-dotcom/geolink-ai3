from agent_tool_catalog import build_agent_tool_runtime


def test_catalog_exposes_only_reviewed_bounded_tools(tmp_path):
    registry, runtime, tools = build_agent_tool_runtime(str(tmp_path / "audit.sqlite3"))

    names = {item["name"] for item in registry.list_tools()}
    assert names == {
        "describe_numeric_series",
        "compute_slope_factor_of_safety",
        "evaluate_linear_expression",
        "read_tabular_or_json_file",
    }
    assert {tool.__name__ for tool in tools} == names
    assert runtime.mode == "live"


def test_catalog_executes_safe_math_with_durable_audit(tmp_path):
    _, runtime, _ = build_agent_tool_runtime(str(tmp_path / "audit.sqlite3"))

    result = runtime.execute(
        "evaluate_linear_expression",
        {"expression": "sqrt(81) + x", "variables": {"x": 2}},
        actor_role="researcher",
    )

    assert result["ok"] is True
    assert result["status"] == "completed"
    assert result["result"]["result"] == 11.0
    assert result["audit_persisted"] is True
    events = runtime.list_audit_events(limit=10)
    assert [event["status"] for event in events[:2]] == ["completed", "started"]


def test_catalog_rejects_invalid_array_items_and_nested_object_values(tmp_path):
    _, runtime, _ = build_agent_tool_runtime(str(tmp_path / "audit.sqlite3"))

    bad_array = runtime.execute(
        "describe_numeric_series", {"values": [1, "two"]}, actor_role="general",
    )
    oversized_array = runtime.execute(
        "describe_numeric_series", {"values": [1] * 1001}, actor_role="general",
    )
    bad_variables = runtime.execute(
        "evaluate_linear_expression",
        {"expression": "x + 1", "variables": {"x": "1"}},
        actor_role="general",
    )

    assert bad_array["status"] == "invalid"
    assert oversized_array["status"] == "invalid"
    assert bad_variables["status"] == "invalid"


def test_catalog_does_not_register_external_or_paid_connectors(tmp_path):
    registry, runtime, _ = build_agent_tool_runtime(str(tmp_path / "audit.sqlite3"))

    for unsafe_name in (
        "inspect_database_schema",
        "query_sql_database",
        "call_rest_api",
        "generate_image_file",
    ):
        result = runtime.execute(unsafe_name, {}, actor_role="admin")
        assert result["status"] == "denied"
        assert registry.get(unsafe_name) is None
