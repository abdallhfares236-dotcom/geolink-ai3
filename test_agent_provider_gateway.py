import pytest
from agent_protocol import AgentMessage,AgentToolCall,AgentToolSpec
from agent_provider_gateway import AgentProviderError,ProviderNeutralAgentGateway

class Guard:
    def __init__(self): self.reservations=[]; self.settlements=[]; self.releases=[]
    def reserve(self,**kw): item={"id":len(self.reservations)+1}; self.reservations.append((item,kw)); return item
    def settle(self,reservation,**kw): self.settlements.append((reservation,kw))
    def release(self,reservation): self.releases.append(reservation)

def spec():
    return AgentToolSpec("workspace.read","Read workspace file",{"type":"object","properties":{"path":{"type":"string"}},"required":["path"],"additionalProperties":False})

def test_openai_tool_call_normalizes_and_settles_budget():
    guard=Guard(); captured={}
    def transport(**kw):
        captured.update(kw)
        return {"choices":[{"finish_reason":"tool_calls","message":{"content":"","tool_calls":[
            {"id":"call_123","function":{"name":"workspace.read","arguments":'{"path":"docs/README.md"}'}}]}}],
            "usage":{"prompt_tokens":17,"completion_tokens":5,"total_tokens":22}}
    gateway=ProviderNeutralAgentGateway("openai","gpt-test",api_key="test-key",budget_guard=guard,
        transport=transport,environ={"OPENAI_API_KEY":"test-key"})
    turn=gateway.generate_agent_step([AgentMessage(role="user",content="read docs")],tools=[spec()])
    assert turn.tool_calls==(AgentToolCall("call_123","workspace.read",{"path":"docs/README.md"}),)
    assert turn.usage=={"input_tokens":17,"output_tokens":5,"total_tokens":22}
    assert captured["url"]=="https://api.openai.com/v1/chat/completions"
    assert captured["body"]["tools"][0]["function"]["name"]=="workspace.read"
    assert guard.reservations and guard.settlements and not guard.releases

def test_anthropic_tool_use_and_tool_result_history():
    captured={}
    def transport(**kw):
        captured.update(kw)
        return {"content":[{"type":"text","text":"Inspecting."},{"type":"tool_use","id":"toolu_123",
            "name":"workspace.read","input":{"path":"README.md"}}],"stop_reason":"tool_use",
            "usage":{"input_tokens":9,"output_tokens":4}}
    gateway=ProviderNeutralAgentGateway("anthropic","claude-test",api_key="test-key",budget_guard=Guard(),
        transport=transport,environ={"ANTHROPIC_API_KEY":"test-key"})
    turn=gateway.generate_agent_step([AgentMessage(role="user",content="read"),
        AgentMessage(role="assistant",tool_calls=(AgentToolCall("toolu_prev","workspace.read",{"path":"old.txt"}),)),
        AgentMessage(role="tool",content='{"ok":true}',tool_call_id="toolu_prev",name="workspace.read")],tools=[spec()])
    assert turn.content=="Inspecting." and turn.tool_calls[0].id=="toolu_123"
    assert turn.usage=={"input_tokens":9,"output_tokens":4,"total_tokens":13}
    assert captured["headers"]["anthropic-version"]=="2023-06-01"
    assert captured["body"]["messages"][-1]["content"][0]["type"]=="tool_result"

def test_paid_provider_fails_closed_without_budget_guard():
    with pytest.raises(AgentProviderError,match="budget guard"):
        ProviderNeutralAgentGateway("openai","gpt-test",api_key="test-key",environ={"OPENAI_API_KEY":"test-key"})

def test_openrouter_requires_explicit_allowlisted_free_model():
    with pytest.raises(AgentProviderError,match="free-only"):
        ProviderNeutralAgentGateway("openrouter","model-free",api_key="test-key",allow_free_calls=True,
            allowed_providers=("openrouter",),environ={"OPENROUTER_API_KEY":"test-key"})
    gateway=ProviderNeutralAgentGateway("openrouter","org/model:free",api_key="test-key",allow_free_calls=True,
        allowed_providers=("openrouter",),transport=lambda **kw:{"choices":[{"message":{"content":"free response"}}]},
        environ={"OPENROUTER_API_KEY":"test-key"})
    assert gateway.generate_agent_step([AgentMessage(role="user",content="hello")]).content=="free response"

def test_budget_reservation_released_when_transport_fails():
    guard=Guard()
    def fail(**kw): raise AgentProviderError("transport blocked")
    gateway=ProviderNeutralAgentGateway("deepseek","deepseek-test",api_key="test-key",budget_guard=guard,
        transport=fail,environ={"DEEPSEEK_API_KEY":"test-key"})
    with pytest.raises(AgentProviderError): gateway.generate_agent_step([AgentMessage(role="user",content="hello")])
    assert len(guard.reservations)==1 and guard.releases==[guard.reservations[0][0]] and not guard.settlements

def test_tool_call_arguments_must_be_json_objects():
    gateway=ProviderNeutralAgentGateway("openai","gpt-test",api_key="test-key",budget_guard=Guard(),
        transport=lambda **kw:{"choices":[{"message":{"tool_calls":[{"id":"bad","function":{
            "name":"workspace.read","arguments":'["not","object"]'}}]}}]},
        environ={"OPENAI_API_KEY":"test-key"})
    with pytest.raises(AgentProviderError,match="JSON object"):
        gateway.generate_agent_step([AgentMessage(role="user",content="read")],tools=[spec()])


def test_settlement_failure_keeps_reservation_for_reconciliation():
    class BrokenSettlement(Guard):
        def settle(self, reservation, **kwargs):
            raise RuntimeError("ledger unavailable")

    guard = BrokenSettlement()
    gateway = ProviderNeutralAgentGateway(
        "openai", "gpt-test", api_key="test-key", budget_guard=guard,
        transport=lambda **kw: {"choices":[{"message":{"content":"billable result"}}]},
        environ={"OPENAI_API_KEY":"test-key"},
    )
    with pytest.raises(AgentProviderError, match="retained for reconciliation"):
        gateway.generate_agent_step([AgentMessage(role="user",content="hello")])
    assert len(guard.reservations) == 1
    assert not guard.releases


def test_undeclared_tool_proposals_are_rejected():
    gateway = ProviderNeutralAgentGateway(
        "openai", "gpt-test", api_key="test-key", budget_guard=Guard(),
        transport=lambda **kw: {"choices":[{"message":{"tool_calls":[{
            "id":"call_unknown","function":{"name":"admin.delete","arguments":"{}"}
        }]}}]},
        environ={"OPENAI_API_KEY":"test-key"},
    )
    with pytest.raises(AgentProviderError, match="not declared"):
        gateway.generate_agent_step([AgentMessage(role="user",content="hello")],tools=[spec()])
