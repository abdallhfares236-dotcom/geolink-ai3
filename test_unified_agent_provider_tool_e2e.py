from agent_engine import GeoLinkAgentEngine
from agent_protocol import AgentMessage
from agent_provider_gateway import ProviderNeutralAgentGateway
from tool_audit_store import ToolAuditStore
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry

def test_unified_chat_provider_tool_runtime_end_to_end_uses_mocked_transport(tmp_path):
    transport_calls=[]
    def transport(**kwargs):
        transport_calls.append(kwargs)
        if len(transport_calls)==1:
            return {"choices":[{"finish_reason":"tool_calls","message":{
                "content":"I will run the approved calculation.",
                "tool_calls":[{"id":"call_e2e_1","type":"function","function":{
                    "name":"safe_echo","arguments":'{"value":"hello"}'
                }}],
            }}],"usage":{"prompt_tokens":20,"completion_tokens":8,"total_tokens":28}}
        return {"choices":[{"finish_reason":"stop","message":{
            "content":"The governed tool returned a simulated result."
        }}],"usage":{"prompt_tokens":30,"completion_tokens":10,"total_tokens":40}}

    gateway=ProviderNeutralAgentGateway(
        "openrouter","vendor/model:free",allow_free_calls=True,
        allowed_providers=("openrouter",),api_key="test-openrouter-token",
        environ={"OPENROUTER_API_KEY":"test-openrouter-token"},transport=transport,
    )
    executed=[]
    def safe_echo(value:str):
        executed.append(value)
        return {"echo":value}
    tools=ToolRegistry()
    tools.register(ToolDefinition(
        name="safe_echo",description="Echo a short string",
        input_schema={"type":"object","properties":{"value":{"type":"string","maxLength":20}},
                      "required":["value"],"additionalProperties":False},
        permission="execute_safe",idempotent=True,
    ),handler=safe_echo)
    audit=ToolAuditStore(str(tmp_path/"audit.sqlite3"))
    runtime=ToolExecutionEngine(tools,mode="mock",audit_store=audit)
    engine=GeoLinkAgentEngine(
        gateway=gateway,tools=[safe_echo],tool_execution_engine=runtime,
        tool_actor_id="e2e-chat-1",max_turns=3,max_self_corrections=0,
    )

    result=engine.ask_with_trace("Use the safe echo tool.",role="general")

    assert result["answer"]=="The governed tool returned a simulated result."
    assert len(result["trace"])==1
    assert result["trace"][0]["tool"]=="safe_echo"
    assert result["trace"][0]["ok"] is True
    assert result["trace"][0]["result"]["status"]=="simulated"
    assert executed==[]
    assert len(transport_calls)==2
    second_messages=transport_calls[1]["body"]["messages"]
    assert any(m.get("role")=="assistant" and m.get("tool_calls") for m in second_messages)
    assert any(m.get("role")=="tool" and m.get("tool_call_id")=="call_e2e_1" for m in second_messages)
    events=audit.list_events(limit=10)
    assert any(event["tool"]=="safe_echo" and event["status"]=="simulated" for event in events)
