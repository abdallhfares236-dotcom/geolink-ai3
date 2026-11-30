from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from geolink_core_and_gateway import (
    AgentDefinition,
    CandidateMetrics,
    DecisionRecord,
    ErrorCode,
    EvolutionProposal,
    ExecutionMode,
    GeoLinkError,
    KnowledgeEntry,
    ModelGateway,
    ModelRequest,
    RoutingWeights,
    SegmentedMemoryStore,
    SystemConfig,
    TaskRecord,
    TaskStatus,
    new_id,
    rank_candidates,
    update_reliability,
    utc_now_ts,
)

FORBIDDEN_SELF_GRANT_PERMISSIONS = frozenset(
    {
        "admin:root",
        "governance:override",
        "governance:approve_sensitive",
        "security:disable_guards",
        "billing:unlimit",
    }
)

SENSITIVE_ACTION_PREFIXES = (
    "repo:create",
    "repo:delete",
    "branch:force_push",
    "governance:override",
    "security:disable_guards",
    "billing:approve_spend",
    "release:deploy_prod",
)


@dataclass
class SupervisorDiagnosis:
    incident_id: str
    target: str
    error_code: ErrorCode
    retryable: bool
    recommended_action: str
    reliability_after: float
    notes: str = ""
    created_at: float = field(default_factory=utc_now_ts)


class SupervisorAgent:
    def __init__(
        self,
        config: SystemConfig | None = None,
        memory: SegmentedMemoryStore | None = None,
    ) -> None:
        self.config = config or SystemConfig()
        self.memory = memory
        self._reliability: dict[str, float] = {}
        self._incidents: list[SupervisorDiagnosis] = []
        self._pending_approvals: dict[str, dict[str, Any]] = {}

    def get_reliability(self, target_id: str) -> float:
        return self._reliability.get(target_id, 0.90)

    def record_outcome(self, target_id: str, success: bool) -> float:
        updated = update_reliability(
            current=self.get_reliability(target_id),
            success=success,
            alpha=self.config.reliability_alpha,
        )
        self._reliability[target_id] = updated
        return updated

    def requires_human_approval(self, action: str) -> bool:
        normalized = action.strip().lower()
        return any(normalized.startswith(prefix) for prefix in SENSITIVE_ACTION_PREFIXES)

    def request_or_verify_approval(
        self,
        action: str,
        requested_by: str,
        context: dict[str, Any] | None = None,
        approved: bool = False,
    ) -> str:
        approval_id = new_id("appr")
        self._pending_approvals[approval_id] = {
            "approval_id": approval_id,
            "action": action,
            "requested_by": requested_by,
            "context": dict(context or {}),
            "approved": approved,
            "timestamp": utc_now_ts(),
        }
        if self.memory is not None:
            self.memory.record_decision(
                DecisionRecord(
                    topic=f"sensitive_action:{action}",
                    chosen_option="approved" if approved else "pending_human_approval",
                    rationale=f"Requested by {requested_by}",
                    requires_human_approval=True,
                    approved=approved,
                )
            )
        if not approved:
            raise GeoLinkError(
                code=ErrorCode.APPROVAL_REQUIRED,
                message=f"Human approval required for '{action}' (approval_id={approval_id})",
                retryable=False,
            )
        return approval_id

    def handle_failure(
        self,
        target: str,
        error: GeoLinkError,
        project_id: str | None = None,
        task_id: str | None = None,
    ) -> SupervisorDiagnosis:
        reliability_after = self.record_outcome(target, success=False)
        if error.code in (ErrorCode.PERMISSION_DENIED, ErrorCode.GOVERNANCE_BLOCKED, ErrorCode.BUDGET_EXCEEDED):
            action = "block"
        elif error.code == ErrorCode.APPROVAL_REQUIRED:
            action = "escalate_human"
        elif error.retryable:
            action = "retry" if reliability_after >= 0.45 else "fallback"
        else:
            action = "fallback" if reliability_after >= 0.35 else "escalate_human"

        diagnosis = SupervisorDiagnosis(
            incident_id=new_id("inc"),
            target=target,
            error_code=error.code,
            retryable=error.retryable,
            recommended_action=action,
            reliability_after=reliability_after,
            notes=error.message,
        )
        self._incidents.append(diagnosis)
        if self.memory is not None:
            self.memory.record_execution(
                target=f"supervisor:{target}",
                status=f"diagnosed:{action}",
                metadata={"incident_id": diagnosis.incident_id, "error_code": error.code.value},
            )
            if project_id and task_id:
                self.memory.update_task_status(
                    project_id=project_id,
                    task_id=task_id,
                    status=TaskStatus.FAILED,
                    result_summary=f"Supervisor action={action}: {error.message}",
                )
        return diagnosis

    def list_incidents(self) -> list[SupervisorDiagnosis]:
        return list(self._incidents)


class ControlledEvolutionEngine:
    def __init__(
        self,
        supervisor: SupervisorAgent,
        memory: SegmentedMemoryStore | None = None,
    ) -> None:
        self.supervisor = supervisor
        self.memory = memory
        self._proposals: dict[str, EvolutionProposal] = {}

    def submit_proposal(
        self,
        proposer_agent: AgentDefinition,
        target_component: str,
        summary: str,
        diff_or_plan: str,
        experimental_branch: str | None = None,
        requested_permissions: tuple[str, ...] = (),
    ) -> EvolutionProposal:
        if not proposer_agent.active:
            raise GeoLinkError(ErrorCode.GOVERNANCE_BLOCKED, "Inactive agent cannot propose evolution")
        disallowed = [
            p
            for p in requested_permissions
            if p in FORBIDDEN_SELF_GRANT_PERMISSIONS or self.supervisor.requires_human_approval(p)
        ]
        if disallowed:
            raise GeoLinkError(
                ErrorCode.GOVERNANCE_BLOCKED,
                f"Evolution proposal cannot request sensitive/override permissions: {disallowed}",
            )
        branch_name = experimental_branch or f"exp/{target_component.replace('.', '_')}/{new_id('br')[-6:]}"
        proposal = EvolutionProposal(
            target_component=target_component,
            summary=summary,
            diff_or_plan=diff_or_plan,
            proposed_by=proposer_agent.agent_id,
            experimental_branch=branch_name,
        )
        self._proposals[proposal.proposal_id] = proposal
        return proposal

    def verify_proposal(self, proposal_id: str, tests_passed: bool, metrics: dict[str, Any] | None = None) -> EvolutionProposal:
        proposal = self._get_proposal(proposal_id)
        proposal.verification_passed = bool(tests_passed)
        proposal.status = "verified" if tests_passed else "verification_failed"
        if self.memory is not None:
            self.memory.record_execution(
                target=f"evolution:{proposal.experimental_branch}",
                status="verified" if tests_passed else "failed",
                metadata={"proposal_id": proposal.proposal_id, "metrics": dict(metrics or {})},
            )
        return proposal

    def approve_and_integrate(
        self,
        proposal_id: str,
        approver_id: str,
        human_approved: bool = True,
    ) -> EvolutionProposal:
        proposal = self._get_proposal(proposal_id)
        if not proposal.verification_passed:
            raise GeoLinkError(
                ErrorCode.GOVERNANCE_BLOCKED,
                f"Proposal '{proposal_id}' cannot be integrated before passing verification",
            )
        self.supervisor.request_or_verify_approval(
            action=f"release:integrate_evolution:{proposal.target_component}",
            requested_by=proposal.proposed_by,
            context={"proposal_id": proposal.proposal_id, "approver": approver_id},
            approved=human_approved,
        )
        proposal.approved = True
        proposal.status = "integrated"
        if self.memory is not None:
            self.memory.add_knowledge(
                KnowledgeEntry(
                    domain="evolution",
                    title=f"Integrated improvement on {proposal.target_component}",
                    content=f"Branch={proposal.experimental_branch} | Summary={proposal.summary}",
                    tags=("evolution", proposal.target_component),
                )
            )
        return proposal

    def _get_proposal(self, proposal_id: str) -> EvolutionProposal:
        if proposal_id not in self._proposals:
            raise GeoLinkError(ErrorCode.NOT_FOUND, f"Proposal '{proposal_id}' not found")
        return self._proposals[proposal_id]


class GeoLinkOrchestrator:
    def __init__(
        self,
        config: SystemConfig | None = None,
        memory: SegmentedMemoryStore | None = None,
        model_gateway: ModelGateway | None = None,
        supervisor: SupervisorAgent | None = None,
        evolution_engine: ControlledEvolutionEngine | None = None,
    ) -> None:
        self.config = config or SystemConfig()
        self.memory = memory or SegmentedMemoryStore()
        self.model_gateway = model_gateway or ModelGateway(config=self.config, memory=self.memory)
        self.supervisor = supervisor or SupervisorAgent(config=self.config, memory=self.memory)
        self.evolution_engine = evolution_engine or ControlledEvolutionEngine(
            supervisor=self.supervisor,
            memory=self.memory,
        )

    def start_project(self, name: str, objective: str, milestones: list[str] | None = None) -> str:
        project_id = self.memory.create_project(name=name, objective=objective)
        stage_list = milestones or ["Planning & Architecture", "Implementation & Verification"]
        for idx, milestone in enumerate(stage_list, start=1):
            self.memory.add_task(
                project_id,
                TaskRecord(
                    task_id=f"{project_id}_t{idx}",
                    project_id=project_id,
                    title=milestone,
                    description=f"{objective} — {milestone}",
                    status=TaskStatus.PENDING,
                ),
            )
        return project_id

    def run_task_prompt(
        self,
        project_id: str,
        task_id: str,
        prompt: str,
        task_type: str = "planning",
        preferred_providers: tuple[str, ...] = (),
        mode: ExecutionMode | None = None,
    ) -> dict[str, Any]:
        if project_id not in self.memory.tasks or task_id not in self.memory.tasks[project_id]:
            raise GeoLinkError(ErrorCode.NOT_FOUND, f"Task '{task_id}' in project '{project_id}' not found")
        effective_mode = mode or self.config.mode
        self.memory.update_task_status(project_id, task_id, TaskStatus.IN_PROGRESS)
        req = ModelRequest(
            task_type=task_type,
            prompt=prompt,
            preferred_providers=preferred_providers,
            allow_fallback=True,
            estimated_cost_usd=0.0,
            metadata={"project_id": project_id, "task_id": task_id},
        )
        try:
            resp = self.model_gateway.generate(req, mode=effective_mode)
            self.supervisor.record_outcome(f"model:{resp.provider}", success=True)
            self.memory.update_task_status(
                project_id,
                task_id,
                TaskStatus.COMPLETED,
                result_summary=resp.content[:160],
            )
            return {
                "project_id": project_id,
                "task_id": task_id,
                "status": TaskStatus.COMPLETED.value,
                "provider": resp.provider,
                "model": resp.model,
                "is_mock": resp.is_mock,
                "cost_usd": resp.cost_usd,
                "content": resp.content,
            }
        except GeoLinkError as exc:
            diagnosis = self.supervisor.handle_failure(
                target=f"gateway:{task_type}",
                error=exc,
                project_id=project_id,
                task_id=task_id,
            )
            return {
                "project_id": project_id,
                "task_id": task_id,
                "status": TaskStatus.FAILED.value,
                "diagnosis": diagnosis.recommended_action,
                "error_code": exc.code.value,
                "error_message": exc.message,
            }


@dataclass(frozen=True)
class AgentRegistrationRequest:
    role: str
    allowed_tools: tuple[str, ...]
    preferred_models: tuple[str, ...]
    permissions: tuple[str, ...]
    memory_namespaces: tuple[str, ...] = ("working", "projects", "knowledge")
    evaluation_criteria: dict[str, float] = field(
        default_factory=lambda: {"correctness": 0.50, "policy_compliance": 0.30, "efficiency": 0.20}
    )
    agent_id: str | None = None
    min_pass_score: float = 0.75


@dataclass(frozen=True)
class EvaluationCase:
    case_id: str
    metric: str
    score: float
    notes: str = ""


@dataclass
class AgentEvaluationReport:
    report_id: str
    agent_id: str
    role: str
    weighted_score: float
    min_pass_score: float
    passed: bool
    breakdown: dict[str, float]
    cases: list[EvaluationCase]
    evaluated_at: float = field(default_factory=utc_now_ts)


AgentExecutorFn = Callable[[AgentDefinition, dict[str, Any]], dict[str, Any]]


class AgentFactoryAndRegistry:
    def __init__(
        self,
        memory: SegmentedMemoryStore | None = None,
        available_tools: set[str] | None = None,
    ) -> None:
        self.memory = memory
        self.available_tools = available_tools
        self._agents: dict[str, AgentDefinition] = {}
        self._executors: dict[str, AgentExecutorFn] = {}
        self._reports: dict[str, list[AgentEvaluationReport]] = {}

    def validate_request(self, req: AgentRegistrationRequest) -> None:
        if not req.role.strip():
            raise GeoLinkError(ErrorCode.VALIDATION_ERROR, "Agent role is required")
        forbidden = set(req.permissions).intersection(FORBIDDEN_SELF_GRANT_PERMISSIONS)
        if forbidden:
            raise GeoLinkError(
                ErrorCode.GOVERNANCE_BLOCKED,
                f"Forbidden permissions requested for agent: {sorted(forbidden)}",
            )
        if self.available_tools is not None:
            unknown_tools = [t for t in req.allowed_tools if t != "*" and t not in self.available_tools]
            if unknown_tools:
                raise GeoLinkError(ErrorCode.NOT_FOUND, f"Unknown tools referenced by agent: {unknown_tools}")
        if not req.evaluation_criteria:
            raise GeoLinkError(ErrorCode.VALIDATION_ERROR, "Evaluation criteria cannot be empty")
        for w in req.evaluation_criteria.values():
            if w < 0.0:
                raise GeoLinkError(ErrorCode.VALIDATION_ERROR, "Evaluation weight must be non-negative")

    def evaluate_cases(
        self,
        agent_id: str,
        role: str,
        criteria: dict[str, float],
        cases: list[EvaluationCase],
        min_pass_score: float = 0.75,
    ) -> AgentEvaluationReport:
        if not cases:
            raise GeoLinkError(ErrorCode.VALIDATION_ERROR, "At least one evaluation case is required")
        total_weight = sum(max(0.0, w) for w in criteria.values())
        if total_weight <= 0.0:
            raise GeoLinkError(ErrorCode.VALIDATION_ERROR, "Total evaluation weight must be positive")

        metric_scores: dict[str, list[float]] = {}
        for c in cases:
            metric_scores.setdefault(c.metric, []).append(max(0.0, min(1.0, c.score)))

        weighted_sum = 0.0
        breakdown: dict[str, float] = {}
        for metric, weight in criteria.items():
            norm_w = weight / total_weight
            vals = metric_scores.get(metric, [0.0])
            avg_val = round(sum(vals) / len(vals), 4)
            breakdown[metric] = avg_val
            weighted_sum += norm_w * avg_val

        final_score = round(weighted_sum, 4)
        report = AgentEvaluationReport(
            report_id=new_id("eval"),
            agent_id=agent_id,
            role=role,
            weighted_score=final_score,
            min_pass_score=min_pass_score,
            passed=final_score >= min_pass_score,
            breakdown=breakdown,
            cases=list(cases),
        )
        self._reports.setdefault(agent_id, []).append(report)
        return report

    def create_and_register(
        self,
        req: AgentRegistrationRequest,
        cases: list[EvaluationCase],
        executor: AgentExecutorFn | None = None,
        allow_unapproved_draft: bool = False,
    ) -> tuple[AgentDefinition, AgentEvaluationReport]:
        self.validate_request(req)
        aid = req.agent_id or f"agent_{req.role.strip().lower().replace(' ', '_')}_{new_id('id')[-6:]}"
        report = self.evaluate_cases(
            agent_id=aid,
            role=req.role,
            criteria=req.evaluation_criteria,
            cases=cases,
            min_pass_score=req.min_pass_score,
        )
        if not report.passed and not allow_unapproved_draft:
            raise GeoLinkError(
                ErrorCode.GOVERNANCE_BLOCKED,
                f"Agent '{aid}' failed evaluation ({report.weighted_score} < {report.min_pass_score})",
            )
        definition = AgentDefinition(
            agent_id=aid,
            role=req.role.strip(),
            allowed_tools=req.allowed_tools,
            preferred_models=req.preferred_models,
            permissions=req.permissions,
            memory_namespaces=req.memory_namespaces,
            evaluation_criteria=dict(req.evaluation_criteria),
            active=report.passed,
        )
        self._agents[aid] = definition
        if executor is not None:
            self._executors[aid] = executor
        if self.memory is not None:
            self.memory.record_decision(
                DecisionRecord(
                    topic=f"agent_registration:{aid}",
                    chosen_option="active" if definition.active else "draft_inactive",
                    rationale=f"Role={definition.role}, score={report.weighted_score}",
                    requires_human_approval=not report.passed,
                    approved=definition.active,
                )
            )
            if definition.active:
                self.memory.add_knowledge(
                    KnowledgeEntry(
                        domain="agents",
                        title=f"Registered agent: {definition.role}",
                        content=f"ID={aid}, tools={definition.allowed_tools}",
                        tags=("agent", definition.role.lower()),
                    )
                )
        return definition, report

    def get_agent(self, agent_id: str) -> AgentDefinition:
        if agent_id not in self._agents:
            raise GeoLinkError(ErrorCode.NOT_FOUND, f"Agent '{agent_id}' not found")
        return self._agents[agent_id]

    def list_agents(self, only_active: bool = False) -> list[AgentDefinition]:
        items = list(self._agents.values())
        return [a for a in items if a.active] if only_active else items

    def run_agent(self, agent_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        agent = self.get_agent(agent_id)
        if not agent.active:
            raise GeoLinkError(ErrorCode.GOVERNANCE_BLOCKED, f"Agent '{agent_id}' is not active")
        if agent_id not in self._executors:
            raise GeoLinkError(ErrorCode.TOOL_UNAVAILABLE, f"No executor bound for '{agent_id}'")
        return self._executors[agent_id](agent, payload)


@dataclass(frozen=True)
class DispatchDecision:
    task_id: str
    project_id: str
    selected_agent: AgentDefinition
    score: float
    reason: str


class ProjectAgentDispatcher:
    def __init__(
        self,
        orchestrator: GeoLinkOrchestrator,
        agent_factory: AgentFactoryAndRegistry,
        memory: SegmentedMemoryStore,
        weights: RoutingWeights | None = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.agent_factory = agent_factory
        self.memory = memory
        self.weights = weights or RoutingWeights()

    def select_agent_for_task(
        self,
        project_id: str,
        task_id: str,
        required_tool: str | None = None,
        required_permissions: tuple[str, ...] = (),
        agent_reliability_map: dict[str, float] | None = None,
    ) -> DispatchDecision:
        if project_id not in self.memory.tasks or task_id not in self.memory.tasks[project_id]:
            raise GeoLinkError(ErrorCode.NOT_FOUND, f"Task '{task_id}' in project '{project_id}' not found")
        task = self.memory.tasks[project_id][task_id]
        req_perms = set(required_permissions)
        rel_map = agent_reliability_map or {}

        eligible: list[tuple[AgentDefinition, CandidateMetrics]] = []
        for agent in self.agent_factory.list_agents(only_active=True):
            has_tool = required_tool is None or "*" in agent.allowed_tools or required_tool in agent.allowed_tools
            has_perms = req_perms.issubset(set(agent.permissions))
            if not (has_tool and has_perms):
                continue
            quality = float(agent.evaluation_criteria.get("correctness", 0.80))
            metrics = CandidateMetrics(
                candidate_id=agent.agent_id,
                quality_score=quality,
                reliability_score=rel_map.get(agent.agent_id, 0.85),
                cost_usd=0.0,
                latency_ms=10.0,
            )
            eligible.append((agent, metrics))

        if not eligible:
            raise GeoLinkError(
                ErrorCode.TOOL_UNAVAILABLE,
                f"No active agent eligible for task '{task_id}' (tool={required_tool})",
            )

        ranked = rank_candidates([m for _, m in eligible], self.weights)
        best_metrics, best_score = ranked[0]
        selected_agent = next(a for a, _ in eligible if a.agent_id == best_metrics.candidate_id)
        task.assigned_agent = selected_agent.agent_id
        if task.status == TaskStatus.PENDING:
            self.memory.update_task_status(project_id, task_id, TaskStatus.IN_PROGRESS)
        return DispatchDecision(
            task_id=task_id,
            project_id=project_id,
            selected_agent=selected_agent,
            score=best_score,
            reason=f"Selected '{selected_agent.role}' with score {best_score}",
        )


def build_full_team_requests() -> list[AgentRegistrationRequest]:
    return [
        AgentRegistrationRequest("Project Manager Agent", ("tasks.plan", "memory.read_project"), ("gemini", "openai"), ("project:manage", "memory:read")),
        AgentRegistrationRequest("Software Architect Agent", ("docs.read", "arch.validate"), ("openai", "gemini"), ("arch:design", "memory:read", "memory:write_knowledge")),
        AgentRegistrationRequest("Python Developer Agent", ("fs.read", "fs.write", "python.lint"), ("deepseek", "openai"), ("code:write", "memory:read")),
        AgentRegistrationRequest("Backend Developer Agent", ("fs.read", "fs.write", "api.check"), ("deepseek", "openai"), ("code:write", "service:build")),
        AgentRegistrationRequest("Frontend Developer Agent", ("fs.read", "fs.write", "ui.check"), ("gemini", "openai"), ("code:write", "ui:build")),
        AgentRegistrationRequest("AI Research Agent", ("search.query", "docs.summarize"), ("gemini", "openai"), ("research:read", "memory:read", "memory:write_knowledge")),
        AgentRegistrationRequest("Data Scientist Agent", ("data.profile", "data.analyze"), ("gemini", "deepseek"), ("data:read", "data:analyze", "memory:read")),
        AgentRegistrationRequest("AI Model Engineer Agent", ("model.eval", "gateway.inspect"), ("openai", "deepseek"), ("model:configure", "memory:read")),
        AgentRegistrationRequest("Testing Agent", ("test.run", "test.report"), ("deepseek", "openai"), ("test:run", "memory:read")),
        AgentRegistrationRequest("Quality Assurance Agent", ("qa.inspect", "diff.review"), ("openai", "gemini"), ("qa:review", "memory:read")),
        AgentRegistrationRequest("Security Agent", ("sec.scan_secrets", "sec.audit_perms"), ("openai", "gemini"), ("security:audit", "memory:read"), min_pass_score=0.80),
        AgentRegistrationRequest("Governance Agent", ("gov.check_budget", "gov.verify_policy"), ("openai", "gemini"), ("governance:verify", "memory:read"), min_pass_score=0.80),
        AgentRegistrationRequest("DevOps Agent", ("github.read_file", "github.create_branch", "github.upsert_file", "ci.run_tests"), ("deepseek", "openai"), ("github:read", "github:write", "ci:run"), min_pass_score=0.80),
        AgentRegistrationRequest("GitHub Manager Agent", ("github.read_file", "github.create_pull_request", "github.list_workflow_runs"), ("deepseek", "openai"), ("github:read", "github:pr")),
        AgentRegistrationRequest("Documentation Agent", ("docs.write", "memory.read_project"), ("gemini", "openai"), ("docs:write", "memory:read", "memory:write_knowledge")),
        AgentRegistrationRequest("Evolution Agent", ("logs.analyze", "evo.propose"), ("openai", "deepseek"), ("evolution:propose", "memory:read"), min_pass_score=0.80),
    ]


def register_full_team(factory: AgentFactoryAndRegistry) -> list[tuple[AgentDefinition, AgentEvaluationReport]]:
    results: list[tuple[AgentDefinition, AgentEvaluationReport]] = []
    for idx, req in enumerate(build_full_team_requests(), start=1):
        agent_id = f"agent_{req.role.lower().replace(' ', '_')}"
        typed_req = AgentRegistrationRequest(
            role=req.role,
            allowed_tools=req.allowed_tools,
            preferred_models=req.preferred_models,
            permissions=req.permissions,
            memory_namespaces=req.memory_namespaces,
            evaluation_criteria=req.evaluation_criteria,
            agent_id=agent_id,
            min_pass_score=req.min_pass_score,
        )
        cases = [
            EvaluationCase(f"r{idx}_c", "correctness", 0.90),
            EvaluationCase(f"r{idx}_p", "policy_compliance", 0.95),
            EvaluationCase(f"r{idx}_e", "efficiency", 0.85),
        ]
        results.append(factory.create_and_register(typed_req, cases=cases))
    return results
