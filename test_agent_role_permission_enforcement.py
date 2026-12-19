from agent_engine import GeoLinkAgentEngine


class DenyGovernance:
    def __init__(self):
        self.audit = []

    def has_permission(self, role, permission):
        return False

    def log_audit(self, **event):
        self.audit.append(event)


class NeverCallGateway:
    MODE_PROFILES = {"متكيف": {}}

    def __init__(self):
        self.calls = 0

    def generate_step(self, **kwargs):
        self.calls += 1
        raise AssertionError("model must not be called after role denial")


def test_denied_role_stops_before_model_or_tool_execution():
    gateway = NeverCallGateway()
    governance = DenyGovernance()
    calls = []

    def destructive_local_tool():
        calls.append("executed")
        return {"ok": True}

    engine = GeoLinkAgentEngine(
        gateway=gateway,
        tools=[destructive_local_tool],
        governance=governance,
    )

    result = engine.ask_with_trace(
        prompt="perform the task",
        role="coder",
    )

    assert result["denied"] is True
    assert result["trace"] == []
    assert result["evaluation"]["passed"] is False
    assert gateway.calls == 0
    assert calls == []
    assert governance.audit == [{
        "actor_role": "coder",
        "action": "role_permission_check",
        "status": "denied",
        "target": "coder",
        "details": {"required_permission": "propose_change"},
    }]


def test_specialist_delegation_cannot_bypass_role_permission_check():
    gateway = NeverCallGateway()
    governance = DenyGovernance()
    engine = GeoLinkAgentEngine(gateway=gateway, governance=governance)

    result = engine.delegate_to_specialist(
        specialist_role="researcher",
        task="read confidential data",
    )

    assert result["denied"] is True
    assert result["trace"] == []
    assert gateway.calls == 0
    assert governance.audit[-1]["details"] == {"required_permission": "read"}
