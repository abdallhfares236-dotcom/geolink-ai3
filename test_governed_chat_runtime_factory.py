import pytest

from governed_chat_runtime_factory import build_governed_chat_tool_runtime


def test_governed_chat_runtime_defaults_to_existing_legacy_mode():
    assert build_governed_chat_tool_runtime(
        api_integration=object(), approval_store=object(), environ={}
    ) is None


def test_governed_chat_runtime_fails_closed_when_separate_registries_are_both_enabled():
    with pytest.raises(ValueError, match="separate runtime registries"):
        build_governed_chat_tool_runtime(
            api_integration=object(),
            approval_store=object(),
            environ={
                "GEOLINK_ENABLE_GOVERNED_API_TOOLS": "true",
                "GEOLINK_ENABLE_GOVERNED_MATH_TOOLS": "true",
            },
        )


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
