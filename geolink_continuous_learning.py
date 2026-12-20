from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from agent_evaluation import AgentEvaluationLedger

from geolink_agents_and_orchestrator import (
    AgentFactoryAndRegistry,
    GeoLinkOrchestrator,
)
from geolink_core_and_gateway import (
    ExecutionMode,
    SegmentedMemoryStore,
)


@dataclass
class AgentSkillMetric:
    agent_id: str
    role: str
    tasks_completed: int = 0
    tasks_failed: int = 0
    drills_passed: int = 0
    mock_drills: int = 0
    reliability_score: float = 0.50
    learned_patterns: list[str] = field(default_factory=list)


@dataclass
class TrainingDrillResult:
    drill_id: str
    agent_id: str
    scenario: str
    passed: bool
    new_reliability: float
    lesson_learned: str
    timestamp: str
    evidence_class: str = "mock_simulation"
    counts_toward_reliability: bool = False


class ContinuousLearningEngine:
    """Enables self-evaluation, zero-cost MOCK training drills, and gated capability upgrades."""

    def __init__(
        self,
        orchestrator: GeoLinkOrchestrator,
        factory: AgentFactoryAndRegistry,
        memory: SegmentedMemoryStore,
    ) -> None:
        self.orchestrator = orchestrator
        self.factory = factory
        self.memory = memory
        self.metrics: dict[str, AgentSkillMetric] = {}
        self.drill_history: list[TrainingDrillResult] = []
        self.evaluation_ledger = AgentEvaluationLedger()

    def _ensure_metric(self, agent_id: str) -> AgentSkillMetric:
        if agent_id not in self.metrics:
            agent = self.factory.get_agent(agent_id)
            self.metrics[agent_id] = AgentSkillMetric(agent_id=agent_id, role=agent.role)
        return self.metrics[agent_id]

    def record_task_outcome(
        self,
        agent_id: str,
        success: bool,
        note: str = "",
        *,
        evidence_ref: str = "",
        evidence_source: str = "production_task",
        evidence_verified: bool = False,
    ) -> AgentSkillMetric:
        """Record an operational outcome; confidence changes only with verified evidence."""
        metric = self._ensure_metric(agent_id)
        if success:
            metric.tasks_completed += 1
        else:
            metric.tasks_failed += 1
            if note:
                metric.learned_patterns.append(f"Avoid failure pattern: {note}")

        if evidence_ref or evidence_verified:
            self.evaluation_ledger.record(
                agent_id=agent_id,
                source=evidence_source,
                passed=bool(success),
                verified=bool(evidence_verified),
                evidence_ref=evidence_ref,
            )
        report = self.evaluation_ledger.report(agent_id)
        if report["verified_samples"]:
            metric.reliability_score = report["posterior_mean"]
        return metric

    def run_training_drill(
        self,
        project_id: str,
        agent_id: str,
        drill_scenario: str,
        task_type: str = "research",
    ) -> TrainingDrillResult:
        metric = self._ensure_metric(agent_id)
        drill_id = f"drill_{agent_id}_{len(self.drill_history) + 1}"

        result = self.orchestrator.run_task_prompt(
            project_id=project_id,
            task_id=drill_id,
            prompt=f"[SELF-TRAINING DRILL] Role: {metric.role} | Scenario: {drill_scenario}",
            task_type=task_type,
            preferred_providers=("gemini", "openai", "deepseek"),
            mode=ExecutionMode.MOCK,
        )

        is_mock = bool(result.get("is_mock")) or ExecutionMode.MOCK.value == getattr(
            result.get("mode"), "value", result.get("mode")
        )
        passed = result.get("status") in {"completed", "ok", "success"} or is_mock
        counts_toward_reliability = bool(
            passed
            and not is_mock
            and result.get("evidence_verified") is True
            and str(result.get("evidence_ref") or "").strip()
        )
        if is_mock:
            metric.mock_drills += 1
            lesson = (
                "Mock simulation completed; useful for pipeline checks only. "
                "It is not evidence of model or agent capability."
            )
        elif counts_toward_reliability:
            self.evaluation_ledger.record(
                agent_id=agent_id,
                source=str(result.get("evidence_source") or "production_task"),
                passed=bool(passed),
                verified=True,
                evidence_ref=str(result.get("evidence_ref")),
            )
            report = self.evaluation_ledger.report(agent_id)
            metric.reliability_score = report["posterior_mean"]
            metric.drills_passed += 1
            lesson = f"Verified response evidence recorded for: {drill_scenario[:80]}"
            metric.learned_patterns.append(lesson)
            self.memory.knowledge[f"playbook_{drill_id}"] = {
                "agent_id": agent_id,
                "role": metric.role,
                "lesson": lesson,
                "reliability": metric.reliability_score,
                "evidence_ref": str(result.get("evidence_ref")),
            }
        else:
            lesson = "Execution result is unverified; no capability score or playbook was promoted."

        drill_record = TrainingDrillResult(
            drill_id=drill_id,
            agent_id=agent_id,
            scenario=drill_scenario,
            passed=passed,
            new_reliability=metric.reliability_score,
            lesson_learned=lesson,
            timestamp=datetime.now(timezone.utc).isoformat(),
            evidence_class="mock_simulation" if is_mock else "unverified_or_live",
            counts_toward_reliability=counts_toward_reliability,
        )
        self.drill_history.append(drill_record)
        return drill_record

    def propose_team_upgrade(self, target_agent_id: str, upgrade_summary: str) -> str:
        metric = self._ensure_metric(target_agent_id)
        decision = self.evaluation_ledger.promotion_decision(target_agent_id)
        if not decision["eligible_for_review"]:
            raise ValueError(
                "Upgrade proposal blocked: " + "; ".join(decision["reasons"])
            )
        evo_agent = self.factory.get_agent("agent_evolution_agent")
        report = decision["report"]
        proposal = self.orchestrator.evolution_engine.submit_proposal(
            proposer_agent=evo_agent,
            target_component=f"agent_profile:{target_agent_id}",
            summary=upgrade_summary,
            diff_or_plan=(
                f"Evidence-backed review for {metric.role}; "
                f"verified_samples={report['verified_samples']}; "
                f"wilson_lower_bound_95={report['wilson_lower_bound_95']}; "
                f"evidence_ids={','.join(report['evidence_record_ids'])}."
            ),
        )
        # Submission is only a proposal. Test verification and human approval are
        # separate gates and must never be fabricated by this learning engine.
        return proposal.proposal_id

    def get_readiness_report(self) -> dict[str, Any]:
        return {
            "tracked_agents": len(self.metrics),
            "total_drills_executed": len(self.drill_history),
            "mock_drills_executed": sum(1 for d in self.drill_history if d.evidence_class == "mock_simulation"),
            "knowledge_playbooks_stored": len(self.memory.knowledge),
            "evaluation": {
                aid: self.evaluation_ledger.report(aid)
                for aid in self.metrics
            },
            "agents_status": {
                aid: {
                    "role": m.role,
                    "reliability_score": m.reliability_score,
                    "drills_passed": m.drills_passed,
                    "playbooks_count": len(m.learned_patterns),
                }
                for aid, m in self.metrics.items()
            },
        }
