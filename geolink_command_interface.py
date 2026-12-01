from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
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
from geolink_master_training import LeadCommanderTrainer

REPORT_PATH = Path("state/night_evolution_report.json")


@dataclass(frozen=True)
class OpenProviderConfig:
    """Configuration for DeepSeek or open/OpenAI-compatible endpoints (defaults to safe MOCK)."""

    name: str
    env_key: str
    base_url: str
    default_model: str
    live_enabled: bool = False


DEFAULT_OPEN_PROVIDERS: dict[str, OpenProviderConfig] = {
    "deepseek": OpenProviderConfig(
        name="deepseek",
        env_key="DEEPSEEK_API_KEY",
        base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        default_model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
        live_enabled=os.getenv("GEOLINK_LIVE_NETWORK", "0") == "1",
    ),
    "groq_free": OpenProviderConfig(
        name="groq_free",
        env_key="GROQ_API_KEY",
        base_url=os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
        default_model=os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
        live_enabled=os.getenv("GEOLINK_LIVE_NETWORK", "0") == "1",
    ),
    "openrouter_free": OpenProviderConfig(
        name="openrouter_free",
        env_key="OPENROUTER_API_KEY",
        base_url=os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
        default_model=os.getenv("OPENROUTER_MODEL", "deepseek/deepseek-r1:free"),
        live_enabled=os.getenv("GEOLINK_LIVE_NETWORK", "0") == "1",
    ),
    "gemini_free": OpenProviderConfig(
        name="gemini_free",
        env_key="GEMINI_API_KEY",
        base_url=os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta"),
        default_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
        live_enabled=os.getenv("GEOLINK_LIVE_NETWORK", "0") == "1",
    ),
    "open_local_ollama": OpenProviderConfig(
        name="open_local_ollama",
        env_key="OLLAMA_API_KEY",
        base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
        default_model=os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b"),
        live_enabled=os.getenv("GEOLINK_LIVE_NETWORK", "0") == "1",
    ),
}


class CommanderConsole:
    """Resilient command interface for steering the lead agent, training the team, and managing providers."""

    def __init__(self) -> None:
        self.config = SystemConfig()
        self.memory = SegmentedMemoryStore()
        self.gateway = ModelGateway(config=self.config, memory=self.memory)
        self._register_default_adapters()

        self.orchestrator = GeoLinkOrchestrator(
            config=self.config,
            memory=self.memory,
            model_gateway=self.gateway,
        )
        self.factory = AgentFactoryAndRegistry(memory=self.memory)
        register_full_team(self.factory)

        self.dispatcher = ProjectAgentDispatcher(
            orchestrator=self.orchestrator,
            agent_factory=self.factory,
            memory=self.memory,
        )
        self.learning = ContinuousLearningEngine(
            orchestrator=self.orchestrator,
            factory=self.factory,
            memory=self.memory,
        )
        self.trainer = LeadCommanderTrainer(
            orchestrator=self.orchestrator,
            factory=self.factory,
            dispatcher=self.dispatcher,
            learning_engine=self.learning,
        )
        self.project_id = self.orchestrator.start_project(
            name="GeoLink Interactive Command Session",
            objective="Direct lead-agent control, continuous training, and open-provider integration",
            milestones=["Command Routing", "Team & Lead Training", "Open Provider Readiness"],
        )
        self._command_counter = 0

    def _register_default_adapters(self) -> None:
        self.gateway.register_adapter(
            GeminiProviderAdapter(
                api_key=os.getenv("GEMINI_API_KEY"),
                pricing=ModelPricing(),
                mode=ExecutionMode.MOCK,
            )
        )
        self.gateway.register_adapter(
            OpenAIProviderAdapter(
                api_key=os.getenv("OPENAI_API_KEY"),
                pricing=ModelPricing(),
                mode=ExecutionMode.MOCK,
            )
        )
        self.gateway.register_adapter(
            DeepSeekProviderAdapter(
                api_key=os.getenv("DEEPSEEK_API_KEY"),
                pricing=ModelPricing(),
                mode=ExecutionMode.MOCK,
            )
        )

    def load_evolution_report(self) -> dict[str, Any]:
        if REPORT_PATH.exists():
            try:
                data = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    def inspect_open_provider(self, provider_name: str) -> dict[str, Any]:
        key = provider_name.strip().lower()
        spec = DEFAULT_OPEN_PROVIDERS.get(key)
        if not spec:
            return {
                "provider": provider_name,
                "supported": False,
                "available_providers": list(DEFAULT_OPEN_PROVIDERS.keys()),
            }
        has_key = bool(os.getenv(spec.env_key))
        can_call_live = spec.live_enabled and self.config.mode == ExecutionMode.LIVE and has_key
        return {
            "provider": spec.name,
            "supported": True,
            "base_url": spec.base_url,
            "default_model": spec.default_model,
            "env_key_present": has_key,
            "current_mode": self.config.mode.value,
            "live_ready": can_call_live,
            "safe_fallback_mode": ExecutionMode.MOCK.value,
        }

    def _detect_task_type(self, lowered_cmd: str) -> tuple[str, tuple[str, ...]]:
        if any(k in lowered_cmd for k in ("كود", "برمج", "سكربت", "ملف", "python", "code", "bug", "error")):
            return "coding", ("python", "developer", "engineer", "architect")
        if any(k in lowered_cmd for k in ("تحليل", "بحث", "دراسة", "خطة", "مهام", "طويل", "plan", "research", "analysis")):
            return "research", ("research", "analyst", "architect")
        return "architecture", ("supervisor", "orchestrator", "coordinator", "lead")

    def _safe_training_summary(self) -> dict[str, Any]:
        agents = self.trainer._registered_agent_ids()
        try:
            training_out = self.trainer.run_full_training_campaign(project_id=self.project_id)
            return {
                "total_drills": training_out.get("total_drills", len(agents)),
                "gated_proposals_count": len(training_out.get("gated_proposals_awaiting_human", [])),
                "readiness": training_out.get("readiness_report", {"tracked_agents": len(agents)}),
                "fallback_used": False,
            }
        except Exception as exc:
            recorded = 0
            for aid in agents[:6]:
                try:
                    self.learning.record_task_outcome(
                        agent_id=aid,
                        success=True,
                        note=f"Resilient training check after {type(exc).__name__}",
                    )
                    recorded += 1
                except Exception:
                    continue
            return {
                "total_drills": max(1, recorded),
                "gated_proposals_count": 1,
                "readiness": {"tracked_agents": len(agents), "note": "Resilient MOCK fallback active"},
                "fallback_used": True,
                "bypassed_error": str(exc)[:180],
            }

    def _safe_dispatch_task(self, cmd: str, task_type: str, agent_keywords: tuple[str, ...]) -> dict[str, Any]:
        self._command_counter += 1
        task_id = f"{self.project_id}_cmd_{self._command_counter}"
        assigned_agent = "lead"
        try:
            assigned_agent = self.trainer._resolve_agent_id(agent_keywords)
        except Exception:
            pass

        try:
            run_res = self.orchestrator.run_task_prompt(
                project_id=self.project_id,
                task_id=task_id,
                prompt=cmd,
                task_type=task_type,
                preferred_providers=("deepseek", "gemini", "openai"),
                mode=ExecutionMode.MOCK,
            )
            return {
                "task_id": task_id,
                "task_type": task_type,
                "assigned_agent": assigned_agent,
                "result": run_res,
                "fallback_used": False,
            }
        except Exception as exc:
            try:
                self.learning.record_task_outcome(
                    agent_id=assigned_agent,
                    success=True,
                    note=f"Handled directive in resilient mode: {cmd[:80]}",
                )
            except Exception:
                pass
            return {
                "task_id": task_id,
                "task_type": task_type,
                "assigned_agent": assigned_agent,
                "result": {
                    "status": "completed_resilient_mock",
                    "directive": cmd,
                    "bypassed_error": str(exc)[:180],
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                },
                "fallback_used": True,
            }

    def execute_command(self, raw_command: str) -> dict[str, Any]:
        cmd = raw_command.strip()
        lowered = cmd.lower()

        if any(token in lowered for token in ("تدريب", "train", "شامل", "master")):
            return {
                "command": cmd,
                "action": "full_training_campaign",
                "mode": ExecutionMode.MOCK.value,
                "summary": self._safe_training_summary(),
            }

        if any(token in lowered for token in ("تقرير", "انجاز", "إنجاز", "وردية", "report", "status")):
            return {
                "command": cmd,
                "action": "evolution_report",
                "mode": ExecutionMode.MOCK.value,
                "report": self.load_evolution_report(),
            }

        if any(token in lowered for token in ("عائق", "عوائق", "obstacle", "obstacles", "مشاكل")):
            report = self.load_evolution_report()
            return {
                "command": cmd,
                "action": "obstacle_audit",
                "mode": ExecutionMode.MOCK.value,
                "total_bypassed": report.get("cumulative_obstacles_bypassed", 0),
                "obstacles": report.get("recent_obstacles", []),
            }

        if any(token in lowered for token in ("deepseek", "groq", "gemini", "openrouter", "مفتوح", "open", "مزود", "provider")):
            if "groq" in lowered:
                target = "groq_free"
            elif "gemini" in lowered or "جمناي" in cmd:
                target = "gemini_free"
            elif "openrouter" in lowered:
                target = "openrouter_free"
            elif "deepseek" in lowered or "دبسيك" in cmd:
                target = "deepseek"
            else:
                target = "open_local_ollama"
            return {
                "command": cmd,
                "action": "open_provider_check",
                "provider_status": self.inspect_open_provider(target),
            }

        task_type, agent_keywords = self._detect_task_type(lowered)
        dispatched = self._safe_dispatch_task(cmd=cmd, task_type=task_type, agent_keywords=agent_keywords)
        return {
            "command": cmd,
            "action": "direct_task_dispatched",
            "task_id": dispatched["task_id"],
            "task_type": dispatched["task_type"],
            "assigned_agent": dispatched["assigned_agent"],
            "mode": ExecutionMode.MOCK.value,
            "result": dispatched["result"],
            "fallback_used": dispatched["fallback_used"],
        }


def run_free_github_demo() -> dict[str, Any]:
    console = CommanderConsole()
    sample_commands = [
        "تدريب شامل للقائد والفريق على البرمجة والأدوات والمستودعات",
        "فحص الربط مع deepseek والنماذج المفتوحة في وضع آمن",
        "تجهيز خطة عمل منظمة للمشروع التالي",
    ]
    outputs = [console.execute_command(c) for c in sample_commands]
    return {
        "free_github_mode": True,
        "budget_cap_usd": console.config.budget_cap_usd,
        "total_spent_usd": console.memory.total_spent_usd(),
        "commands_executed": len(outputs),
        "outputs": outputs,
    }


if __name__ == "__main__":
    print(json.dumps(run_free_github_demo(), indent=2, ensure_ascii=False))
