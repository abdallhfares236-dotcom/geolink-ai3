from __future__ import annotations

import os
import pytest

from geolink_agents_and_orchestrator import (
    AgentFactoryAndRegistry,
    AgentRegistrationRequest,
    EvaluationCase,
    GeoLinkOrchestrator,
    ProjectAgentDispatcher,
    register_full_team,
)
from geolink_core_and_gateway import (
    DeepSeekProviderAdapter,
    ErrorCode,
    ExecutionMode,
    GeminiProviderAdapter,
    GeoLinkError,
    ModelGateway,
    ModelPricing,
    ModelRequest,
    OpenAIProviderAdapter,
    SegmentedMemoryStore,
    SystemConfig,
    TaskStatus,
)

LIVE_NETWORK_ENABLED = os.getenv("GEOLINK_LIVE_NETWORK", "").strip() == "1"


def test_mock_gateway_and_cost_zero():
    cfg = SystemConfig(mode=ExecutionMode.MOCK, budget_cap_usd=0.0)
    mem = SegmentedMemoryStore()
    gw = ModelGateway(config=cfg, memory=mem)
    gw.register_adapter(GeminiProviderAdapter(mode=ExecutionMode.MOCK))
    gw.register_adapter(OpenAIProviderAdapter(mode=ExecutionMode.MOCK))
    gw.register_adapter(DeepSeekProviderAdapter(mode=ExecutionMode.MOCK))

    resp = gw.generate(ModelRequest(task_type="coding", prompt="hello mock"), mode=ExecutionMode.MOCK)
    assert resp.is_mock is True
    assert resp.cost_usd == 0.0
    assert mem.total_spent_usd() == 0.0


def test_team_registration_dispatch_and_governance():
    cfg = SystemConfig(mode=ExecutionMode.MOCK, budget_cap_usd=0.0)
    mem = SegmentedMemoryStore()
    orch = GeoLinkOrchestrator(config=cfg, memory=mem)
    factory = AgentFactoryAndRegistry(memory=mem)
    dispatcher = ProjectAgentDispatcher(orch, factory, mem)

    team = register_full_team(factory)
    assert len(team) == 16

    # رفض الصلاحيات الممنوعة
    with pytest.raises(GeoLinkError) as perm_exc:
        factory.create_and_register(
            AgentRegistrationRequest("Rogue", ("fs.read",), ("gemini",), ("governance:override",)),
            cases=[EvaluationCase("1", "correctness", 1.0)],
        )
    assert perm_exc.value.code == ErrorCode.GOVERNANCE_BLOCKED

    # إدارة مشروع وتوزيع المهام حسب الأداة والصلاحية
    proj = orch.start_project("GeoLink Test", "Verify team routing", milestones=["Research", "DevOps"])
    d1 = dispatcher.select_agent_for_task(proj, f"{proj}_t1", required_tool="search.query", required_permissions=("research:read",))
    d2 = dispatcher.select_agent_for_task(proj, f"{proj}_t2", required_tool="github.create_branch", required_permissions=("github:write",))
    assert d1.selected_agent.role == "AI Research Agent"
    assert d2.selected_agent.role == "DevOps Agent"
    assert mem.tasks[proj][f"{proj}_t1"].status == TaskStatus.IN_PROGRESS

    # الموافقة البشرية في التطوير المنضبط
    evo_agent = factory.get_agent("agent_evolution_agent")
    prop = orch.evolution_engine.submit_proposal(evo_agent, "gateway", "Improve stability", "Plan")
    orch.evolution_engine.verify_proposal(prop.proposal_id, tests_passed=True)
    with pytest.raises(GeoLinkError) as appr_exc:
        orch.evolution_engine.approve_and_integrate(prop.proposal_id, "human_lead", human_approved=False)
    assert appr_exc.value.code == ErrorCode.APPROVAL_REQUIRED


@pytest.mark.skipif(
    not LIVE_NETWORK_ENABLED or not os.getenv("GEMINI_API_KEY"),
    reason="Requires GEOLINK_LIVE_NETWORK=1 and GEMINI_API_KEY",
)
def test_live_network_gemini():
    cfg = SystemConfig(mode=ExecutionMode.LIVE, budget_cap_usd=0.05)
    gw = ModelGateway(config=cfg)
    gw.register_adapter(
        GeminiProviderAdapter(
            api_key=os.environ["GEMINI_API_KEY"],
            pricing=ModelPricing(),
            mode=ExecutionMode.LIVE,
        )
    )
    resp = gw.generate(ModelRequest(task_type="general", prompt="Reply OK"), mode=ExecutionMode.LIVE)
    assert resp.is_mock is False
    assert len(resp.content.strip()) > 0


@pytest.mark.skipif(
    not LIVE_NETWORK_ENABLED or not os.getenv("OPENAI_API_KEY"),
    reason="Requires GEOLINK_LIVE_NETWORK=1 and OPENAI_API_KEY",
)
def test_live_network_openai():
    cfg = SystemConfig(mode=ExecutionMode.LIVE, budget_cap_usd=0.05)
    gw = ModelGateway(config=cfg)
    gw.register_adapter(
        OpenAIProviderAdapter(
            api_key=os.environ["OPENAI_API_KEY"],
            pricing=ModelPricing(),
            mode=ExecutionMode.LIVE,
        )
    )
    resp = gw.generate(ModelRequest(task_type="general", prompt="Reply OK"), mode=ExecutionMode.LIVE)
    assert resp.is_mock is False
    assert len(resp.content.strip()) > 0


@pytest.mark.skipif(
    not LIVE_NETWORK_ENABLED or not os.getenv("DEEPSEEK_API_KEY"),
    reason="Requires GEOLINK_LIVE_NETWORK=1 and DEEPSEEK_API_KEY",
)
def test_live_network_deepseek():
    cfg = SystemConfig(mode=ExecutionMode.LIVE, budget_cap_usd=0.05)
    gw = ModelGateway(config=cfg)
    gw.register_adapter(
        DeepSeekProviderAdapter(
            api_key=os.environ["DEEPSEEK_API_KEY"],
            pricing=ModelPricing(),
            mode=ExecutionMode.LIVE,
        )
    )
    resp = gw.generate(ModelRequest(task_type="general", prompt="Reply OK"), mode=ExecutionMode.LIVE)
    assert resp.is_mock is False
    assert len(resp.content.strip()) > 0
