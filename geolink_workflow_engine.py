from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from typing import Any

from geolink_agents_and_orchestrator import (
    AgentFactoryAndRegistry,
    GeoLinkOrchestrator,
    ProjectAgentDispatcher,
)
from geolink_core_and_gateway import (
    ExecutionMode,
    GeoLinkError,
    SegmentedMemoryStore,
)


@dataclass
class AuditEntry:
    timestamp: str
    project_id: str
    task_id: str
    actor_role: str
    action: str
    status: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class WorkflowStepSpec:
    step_id: str
    title: str
    required_tool: str
    required_permissions: tuple[str, ...]
    task_type: str
    prompt_template: str
    preferred_providers: tuple[str, ...] = ("gemini", "openai", "deepseek")
    requires_human_approval: bool = False


class GeoLinkWorkflowEngine:
    """Runs multi-step project pipelines with context chaining, audit logging, and approval gates."""

    def __init__(
        self,
        orchestrator: GeoLinkOrchestrator,
        factory: AgentFactoryAndRegistry,
        dispatcher: ProjectAgentDispatcher,
        memory: SegmentedMemoryStore,
    ) -> None:
        self.orchestrator = orchestrator
        self.factory = factory
        self.dispatcher = dispatcher
        self.memory = memory
        self.audit_log: list[AuditEntry] = []

    def _record_audit(
        self,
        project_id: str,
        task_id: str,
        actor_role: str,
        action: str,
        status: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.audit_log.append(
            AuditEntry(
                timestamp=datetime.now(timezone.utc).isoformat(),
                project_id=project_id,
                task_id=task_id,
                actor_role=actor_role,
                action=action,
                status=status,
                details=details or {},
            )
        )

    def run_pipeline(
        self,
        project_id: str,
        steps: list[WorkflowStepSpec],
        approved_steps: set[str] | None = None,
        mode: ExecutionMode | None = None,
    ) -> dict[str, Any]:
        approved = approved_steps or set()
        previous_output = ""
        step_results: list[dict[str, Any]] = []

        for idx, step in enumerate(steps, start=1):
            task_id = f"{project_id}_{step.step_id}"

            if step.requires_human_approval and step.step_id not in approved:
                self._record_audit(
                    project_id=project_id,
                    task_id=task_id,
                    actor_role="Governance / Human Gate",
                    action="pipeline_step_gated",
                    status="blocked_pending_approval",
                    details={"step_title": step.title, "step_index": idx},
                )
                step_results.append(
                    {
                        "step_id": step.step_id,
                        "task_id": task_id,
                        "title": step.title,
                        "status": "blocked_pending_approval",
                        "reason": "Human approval required before executing this step",
                    }
                )
                continue

            try:
                dispatch = self.dispatcher.select_agent_for_task(
                    project_id=project_id,
                    task_id=task_id,
                    required_tool=step.required_tool,
                    required_permissions=step.required_permissions,
                )
                enriched_prompt = step.prompt_template.format(
                    previous_output=previous_output or "None (initial step)",
                    step_title=step.title,
                )
                run_output = self.orchestrator.run_task_prompt(
                    project_id=project_id,
                    task_id=task_id,
                    prompt=enriched_prompt,
                    task_type=step.task_type,
                    preferred_providers=step.preferred_providers,
                    mode=mode or self.orchestrator.config.mode,
                )
                output_text = str(run_output.get("response") or run_output.get("content") or "")
                previous_output = output_text

                self._record_audit(
                    project_id=project_id,
                    task_id=task_id,
                    actor_role=dispatch.selected_agent.role,
                    action="pipeline_step_executed",
                    status=str(run_output.get("status", "completed")),
                    details={
                        "step_index": idx,
                        "provider": run_output.get("provider"),
                        "is_mock": run_output.get("is_mock"),
                        "dispatch_score": dispatch.score,
                    },
                )
                step_results.append(
                    {
                        "step_id": step.step_id,
                        "task_id": task_id,
                        "title": step.title,
                        "assigned_role": dispatch.selected_agent.role,
                        "status": run_output.get("status", "completed"),
                        "provider": run_output.get("provider"),
                        "is_mock": run_output.get("is_mock"),
                        "output_preview": output_text[:180],
                    }
                )
            except GeoLinkError as exc:
                self._record_audit(
                    project_id=project_id,
                    task_id=task_id,
                    actor_role="Dispatcher / Orchestrator",
                    action="pipeline_step_failed",
                    status="error",
                    details={"error_code": exc.code.value, "message": str(exc)},
                )
                step_results.append(
                    {
                        "step_id": step.step_id,
                        "task_id": task_id,
                        "title": step.title,
                        "status": "error",
                        "error_code": exc.code.value,
                        "message": str(exc),
                    }
                )

        return {
            "project_id": project_id,
            "steps_total": len(steps),
            "steps_executed": sum(1 for r in step_results if r.get("status") not in {"blocked_pending_approval", "error"}),
            "steps_blocked": sum(1 for r in step_results if r.get("status") == "blocked_pending_approval"),
            "total_spent_usd": self.memory.total_spent_usd(),
            "results": step_results,
            "audit_count": len(self.audit_log),
        }

    def export_markdown_report(self, project_id: str, pipeline_summary: dict[str, Any]) -> str:
        lines = [
            f"# GeoLink Project Execution Report: `{project_id}`",
            "",
            f"- **Steps Executed:** {pipeline_summary.get('steps_executed', 0)} / {pipeline_summary.get('steps_total', 0)}",
            f"- **Steps Blocked (Approval Gate):** {pipeline_summary.get('steps_blocked', 0)}",
            f"- **Total Spent (USD):** {pipeline_summary.get('total_spent_usd', 0.0)}",
            f"- **Audit Entries:** {pipeline_summary.get('audit_count', 0)}",
            "",
            "## Step Results",
        ]
        for item in pipeline_summary.get("results", []):
            lines.append(
                f"- **{item.get('step_id')} ({item.get('title')})** — "
                f"Role: `{item.get('assigned_role', 'N/A')}` | "
                f"Status: `{item.get('status')}` | "
                f"Mock: `{item.get('is_mock', 'N/A')}`"
            )

        lines.extend(["", "## Audit Trail"])
        for entry in self.audit_log:
            if entry.project_id == project_id:
                lines.append(
                    f"- `{entry.timestamp}` | `{entry.task_id}` | **{entry.actor_role}** | "
                    f"`{entry.action}` -> `{entry.status}`"
                )
        return "\n".join(lines)

    def export_audit_json(self) -> str:
        return json.dumps([e.__dict__ for e in self.audit_log], indent=2, ensure_ascii=False)
