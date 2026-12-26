from agent_engine import GeoLinkAgentEngine


class _Runtime:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or {"ok": False, "status": "approval_pending"}

    def execute(self, **kwargs):
        self.calls.append(kwargs)
        return dict(self.result)


def _engine(runtime, principal_provider):
    engine = GeoLinkAgentEngine.__new__(GeoLinkAgentEngine)
    engine.tool_execution_engine = runtime
    engine.actor_context_provider = principal_provider
    return engine


def test_gemini_tool_call_uses_governed_runtime_and_trusted_session_identity():
    runtime = _Runtime()
    engine = _engine(
        runtime,
        lambda: {"authenticated": True, "subject": "session-user-17"},
    )

    result, ok = engine._execute_tool_call(
        tool_name="lookup_record",
        arguments={"record_id": "R-17"},
        actor_role="researcher",
        legacy_handler=lambda **_kwargs: (_ for _ in ()).throw(AssertionError("legacy handler called")),
    )

    assert result["status"] == "approval_pending"
    assert ok is False
    assert runtime.calls == [{
        "tool_name": "lookup_record",
        "arguments": {"record_id": "R-17"},
        "actor_role": "researcher",
        "actor_id": "session-user-17",
    }]


def test_governed_runtime_fails_closed_without_trusted_identity_provider():
    runtime = _Runtime()
    engine = _engine(runtime, None)

    result, ok = engine._execute_tool_call(
        tool_name="sensitive_action",
        arguments={"value": "x"},
        actor_role="general",
        legacy_handler=lambda **_kwargs: {"ok": True},
    )

    assert result["status"] == "approval_identity_required"
    assert ok is False
    assert runtime.calls == []


def test_governed_runtime_fails_closed_for_unauthenticated_session():
    runtime = _Runtime()
    engine = _engine(runtime, lambda: {"authenticated": False, "subject": "forged"})

    result, ok = engine._execute_tool_call(
        tool_name="sensitive_action",
        arguments={"actor_id": "model-controlled"},
        actor_role="general",
        legacy_handler=lambda **_kwargs: {"ok": True},
    )

    assert result["status"] == "approval_identity_required"
    assert ok is False
    assert runtime.calls == []


def test_legacy_direct_execution_remains_only_when_runtime_is_not_injected():
    engine = _engine(None, None)
    called = {}

    def handler(**kwargs):
        called.update(kwargs)
        return {"ok": True, "value": 9}

    result, ok = engine._execute_tool_call(
        tool_name="safe_legacy_tool",
        arguments={"value": 9},
        actor_role="general",
        legacy_handler=handler,
    )

    assert ok is True
    assert result == {"ok": True, "value": 9}
    assert called == {"value": 9}



def test_ui_builder_has_only_its_declared_least_privilege_runtime_permissions():
    from tool_runtime import ToolExecutionEngine

    assert ToolExecutionEngine._has_permission("ui_builder", "read") is True
    assert ToolExecutionEngine._has_permission("ui_builder", "propose_change") is True
    assert ToolExecutionEngine._has_permission("ui_builder", "approve_sensitive") is False
    assert ToolExecutionEngine._has_permission("ui_builder", "run_sandbox") is False
