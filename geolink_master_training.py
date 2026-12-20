from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

from geolink_agents_and_orchestrator import (
    AgentFactoryAndRegistry,
    GeoLinkOrchestrator,
    ProjectAgentDispatcher,
    register_full_team,
)
from geolink_continuous_learning import ContinuousLearningEngine
from geolink_core_and_gateway import (
    DeepSeekProviderAdapter,
    ExecutionMode,
    GeminiProviderAdapter,
    ModelGateway,
    ModelPricing,
    OpenAIProviderAdapter,
    SegmentedMemoryStore,
    SystemConfig,
)


@dataclass(frozen=True)
class DrillSpec:
    preferred_keywords: tuple[str, ...]
    focus_area: str
    task_type: str
    scenario: str
    requires_approval: bool = False


class LeadCommanderTrainer:
    """Trains the lead orchestrator/supervisor agent and all registered team agents in zero-cost MOCK mode."""

    def __init__(
        self,
        orchestrator: GeoLinkOrchestrator,
        factory: AgentFactoryAndRegistry,
        dispatcher: ProjectAgentDispatcher,
        learning_engine: ContinuousLearningEngine,
    ) -> None:
        self.orchestrator = orchestrator
        self.factory = factory
        self.dispatcher = dispatcher
        self.learning_engine = learning_engine

    def _registered_agent_ids(self) -> list[str]:
        if hasattr(self.factory, "agents") and isinstance(self.factory.agents, dict):
            return list(self.factory.agents.keys())
        if hasattr(self.factory, "_agents") and isinstance(self.factory._agents, dict):
            return list(self.factory._agents.keys())
        if hasattr(self.factory, "list_agents"):
            items = self.factory.list_agents()
            return [getattr(a, "agent_id", str(a)) for a in items]
        return []

    def _resolve_agent_id(self, keywords: tuple[str, ...], fallback_index: int = 0) -> str:
        ids = self._registered_agent_ids()
        if not ids:
            raise RuntimeError("No agents registered in AgentFactoryAndRegistry.")
        for kw in keywords:
            for aid in ids:
                if kw.lower() in aid.lower():
                    return aid
        return ids[fallback_index % len(ids)]

    def build_comprehensive_curriculum(self) -> list[DrillSpec]:
        return [
            DrillSpec(
                preferred_keywords=("supervisor", "orchestrator", "coordinator", "project", "lead"),
                focus_area="human_guidance_dialogue",
                task_type="architecture",
                scenario=(
                    "Translate high-level human directives into structured milestones, clarify ambiguous "
                    "scope without over-asking, and enforce human approval before risky actions."
                ),
            ),
            DrillSpec(
                preferred_keywords=("python", "developer", "engineer", "coding", "backend"),
                focus_area="lead_coding_and_architecture",
                task_type="coding",
                scenario=(
                    "Design clean, typed, modular Python components with deterministic error handling, "
                    "clear contracts, and zero hard-coded secrets."
                ),
            ),
            DrillSpec(
                preferred_keywords=("tool", "integration", "api", "gateway", "connector"),
                focus_area="tool_learning_and_io_contracts",
                task_type="architecture",
                scenario=(
                    "Inspect tool schemas, validate required permissions (least privilege), handle "
                    "missing keys or offline/MOCK modes gracefully, and log structured tool outputs."
                ),
            ),
            DrillSpec(
                preferred_keywords=("devops", "release", "ci", "cd", "git", "deploy"),
                focus_area="repository_commits_and_ci_gates",
                task_type="coding",
                scenario=(
                    "Prepare clean repository changes, verify CI test and scenario checks, guard "
                    "branches and secrets, and require explicit human approval before merge/push."
                ),
                requires_approval=True,
            ),
            DrillSpec(
                preferred_keywords=("research", "analyst", "ai"),
                focus_area="research_and_synthesis",
                task_type="research",
                scenario="Synthesize domain requirements, technical trade-offs, and actionable baselines.",
            ),
            DrillSpec(
                preferred_keywords=("architect", "system", "design"),
                focus_area="system_boundaries_and_isolation",
                task_type="architecture",
                scenario="Enforce project memory isolation, clean interfaces, and failure containment.",
            ),
            DrillSpec(
                preferred_keywords=("qa", "test", "quality"),
                focus_area="automated_verification_and_edge_cases",
                task_type="testing",
                scenario="Write deterministic MOCK tests covering edge cases, permission blocks, and retries.",
            ),
            DrillSpec(
                preferred_keywords=("security", "sec", "audit"),
                focus_area="least_privilege_and_secret_hygiene",
                task_type="security",
                scenario="Audit permission scopes, prevent secret leaks, and block unauthorized execution.",
            ),
            DrillSpec(
                preferred_keywords=("governance", "policy", "compliance"),
                focus_area="policy_compliance_and_audit_trails",
                task_type="governance",
                scenario="Verify audit trail completeness, budget caps, and human-in-the-loop sign-off.",
            ),
            DrillSpec(
                preferred_keywords=("evolution", "improve", "learning"),
                focus_area="controlled_self_improvement",
                task_type="architecture",
                scenario="Propose incremental improvements backed by drill evidence and gated by approval.",
            ),
        ]

    def run_full_training_campaign(self, project_id: str) -> dict[str, Any]:
        curriculum = self.build_comprehensive_curriculum()
        campaign_log: list[dict[str, Any]] = []
        gated_upgrades: list[str] = []

        for idx, spec in enumerate(curriculum):
            resolved_agent_id = self._resolve_agent_id(spec.preferred_keywords, fallback_index=idx)
            agent = self.factory.get_agent(resolved_agent_id)

            drill = self.learning_engine.run_training_drill(
                project_id=project_id,
                agent_id=resolved_agent_id,
                drill_scenario=f"[{spec.focus_area}] {spec.scenario}",
                task_type=spec.task_type,
            )

            proposal_id: str | None = None
            upgrade_blocked_reason: str | None = None
            if spec.requires_approval or spec.focus_area in {
                "human_guidance_dialogue",
                "lead_coding_and_architecture",
                "tool_learning_and_io_contracts",
                "repository_commits_and_ci_gates",
            }:
                upgrade_blocked_reason = (
                    "Mock-only training cannot justify a capability upgrade; "
                    "verified task evidence and test records are required."
                )

            campaign_log.append(
                {
                    "executed_agent": resolved_agent_id,
                    "role": getattr(agent, "role", resolved_agent_id),
                    "focus_area": spec.focus_area,
                    "drill_id": drill.drill_id,
                    "passed": drill.passed,
                    "reliability_score": drill.new_reliability,
                    "approval_gate_required": bool(proposal_id),
                    "proposal_id": proposal_id,
                    "upgrade_blocked_reason": upgrade_blocked_reason,
                    "evidence_class": drill.evidence_class,
                    "counts_toward_reliability": drill.counts_toward_reliability,
                }
            )

        return {
            "project_id": project_id,
            "mode": ExecutionMode.MOCK.value,
            "registered_agents": self._registered_agent_ids(),
            "total_drills": len(campaign_log),
            "gated_proposals_awaiting_human": gated_upgrades,
            "blocked_mock_only_upgrades": sum(1 for item in campaign_log if item["upgrade_blocked_reason"]),
            "campaign_log": campaign_log,
            "readiness_report": self.learning_engine.get_readiness_report(),
        }


def run_master_training() -> dict[str, Any]:
    config = SystemConfig()
    memory = SegmentedMemoryStore()
    gateway = ModelGateway(config=config, memory=memory)
    gateway.register_adapter(
        GeminiProviderAdapter(api_key=None, pricing=ModelPricing(), mode=ExecutionMode.MOCK)
    )
    gateway.register_adapter(
        OpenAIProviderAdapter(api_key=None, pricing=ModelPricing(), mode=ExecutionMode.MOCK)
    )
    gateway.register_adapter(
        DeepSeekProviderAdapter(api_key=None, pricing=ModelPricing(), mode=ExecutionMode.MOCK)
    )

    orchestrator = GeoLinkOrchestrator(config=config, memory=memory, model_gateway=gateway)
    factory = AgentFactoryAndRegistry(memory=memory)
    register_full_team(factory)
    dispatcher = ProjectAgentDispatcher(orchestrator=orchestrator, agent_factory=factory, memory=memory)
    learning_engine = ContinuousLearningEngine(orchestrator=orchestrator, factory=factory, memory=memory)

    project_id = orchestrator.start_project(
        name="GeoLink Commander & Full Team Training Campaign",
        objective="Train the lead agent in human dialogue, coding, tool mastery, and repo releases alongside the team",
        milestones=[
            "Lead Agent Dialogue & Coding Drills",
            "Tool Learning & Repository Release Drills",
            "Full Team Readiness & Gated Proposals",
        ],
    )

    trainer = LeadCommanderTrainer(
        orchestrator=orchestrator,
        factory=factory,
        dispatcher=dispatcher,
        learning_engine=learning_engine,
    )
    return trainer.run_full_training_campaign(project_id=project_id)


if __name__ == "__main__":
    print(json.dumps(run_master_training(), indent=2, ensure_ascii=False))
