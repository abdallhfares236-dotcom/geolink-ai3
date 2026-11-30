from __future__ import annotations

import json
import os

from geolink_agents_and_orchestrator import (
    AgentFactoryAndRegistry,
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
    OpenAIProviderAdapter,
    SegmentedMemoryStore,
    SystemConfig,
)


def build_gateway(config: SystemConfig, memory: SegmentedMemoryStore) -> ModelGateway:
    gateway = ModelGateway(config=config, memory=memory)
    gateway.register_adapter(
        GeminiProviderAdapter(
            api_key=os.getenv("GEMINI_API_KEY"),
            pricing=ModelPricing(),
            mode=config.mode,
        )
    )
    gateway.register_adapter(
        OpenAIProviderAdapter(
            api_key=os.getenv("OPENAI_API_KEY"),
            pricing=ModelPricing(),
            mode=config.mode,
        )
    )
    gateway.register_adapter(
        DeepSeekProviderAdapter(
            api_key=os.getenv("DEEPSEEK_API_KEY"),
            pricing=ModelPricing(),
            mode=config.mode,
        )
    )
    return gateway


def run_practical_scenario() -> dict[str, object]:
    config = SystemConfig()
    memory = SegmentedMemoryStore()
    gateway = build_gateway(config=config, memory=memory)
    orchestrator = GeoLinkOrchestrator(config=config, memory=memory, model_gateway=gateway)
    factory = AgentFactoryAndRegistry(memory=memory)
    dispatcher = ProjectAgentDispatcher(orchestrator=orchestrator, agent_factory=factory, memory=memory)

    registered_team = register_full_team(factory)

    project_id = orchestrator.start_project(
        name="B2B Construction & Environmental Platform",
        objective="Build an automated modular workflow with strict governance and low-cost routing",
        milestones=[
            "Market & Technical Research",
            "System Architecture & Security Review",
            "Core Service Implementation",
            "Governance & Release Gate",
        ],
    )

    task_specs = [
        (
            f"{project_id}_t1",
            "search.query",
            ("research:read",),
            "research",
            ("gemini", "openai"),
            "Summarize key workflow stages for a construction and environmental service platform.",
        ),
        (
            f"{project_id}_t2",
            "arch.validate",
            ("arch:design",),
            "architecture",
            ("openai", "gemini"),
            "Outline modular architecture with isolated memory and least-privilege permissions.",
        ),
        (
            f"{project_id}_t3",
            "fs.write",
            ("code:write",),
            "coding",
            ("deepseek", "openai"),
            "Draft a clean Python service contract for task execution and audit logging.",
        ),
    ]

    dispatched_runs: list[dict[str, object]] = []
    for task_id, tool_name, perms, task_type, providers, prompt in task_specs:
        decision = dispatcher.select_agent_for_task(
            project_id=project_id,
            task_id=task_id,
            required_tool=tool_name,
            required_permissions=perms,
        )
        run_res = orchestrator.run_task_prompt(
            project_id=project_id,
            task_id=task_id,
            prompt=prompt,
            task_type=task_type,
            preferred_providers=providers,
            mode=config.mode,
        )
        dispatched_runs.append(
            {
                "task_id": task_id,
                "assigned_role": decision.selected_agent.role,
                "dispatch_score": decision.score,
                "status": run_res["status"],
                "provider": run_res.get("provider"),
                "is_mock": run_res.get("is_mock"),
            }
        )

    evo_agent = factory.get_agent("agent_evolution_agent")
    proposal = orchestrator.evolution_engine.submit_proposal(
        proposer_agent=evo_agent,
        target_component="dispatcher",
        summary="Prioritize high-reliability agents on repeated task types",
        diff_or_plan="Pass supervisor reliability scores into select_agent_for_task",
    )
    orchestrator.evolution_engine.verify_proposal(proposal.proposal_id, tests_passed=True)

    approval_blocked = False
    try:
        orchestrator.evolution_engine.approve_and_integrate(
            proposal_id=proposal.proposal_id,
            approver_id="release_lead",
            human_approved=False,
        )
    except GeoLinkError as exc:
        approval_blocked = exc.code == ErrorCode.APPROVAL_REQUIRED

    return {
        "mode": config.mode.value,
        "budget_cap_usd": config.budget_cap_usd,
        "total_spent_usd": memory.total_spent_usd(),
        "registered_agents_count": len(registered_team),
        "project_id": project_id,
        "tasks_summary": {
            tid: {"title": t.title, "status": t.status.value, "assigned_agent": t.assigned_agent}
            for tid, t in memory.tasks[project_id].items()
        },
        "dispatched_runs": dispatched_runs,
        "evolution_proposal": {
            "proposal_id": proposal.proposal_id,
            "branch": proposal.experimental_branch,
            "verified": proposal.verification_passed,
            "human_approval_enforced": approval_blocked,
        },
        "decisions_recorded": len(memory.decisions),
        "knowledge_entries": len(memory.knowledge),
    }


if __name__ == "__main__":
    summary = run_practical_scenario()
    print(json.dumps(summary, indent=2, ensure_ascii=False))
