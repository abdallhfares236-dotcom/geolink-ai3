from __future__ import annotations

from dataclasses import dataclass
import json
import os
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
    "open_local_ollama": OpenProviderConfig(
        name="open_local_ollama",
        env_key="OLLAMA_API_KEY",
        base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
        default_model=os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b"),
        live_enabled=os.getenv("GEOLINK_LIVE_NETWORK", "0") == "1",
    ),
}


class CommanderConsole:
    """Direct command interface for steering the lead agent, training the team, and managing providers."""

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

    def _register_default_adapters(self) -> None:
        self.gateway.register_adapter(
            GeminiProviderAdapter(api_key=None, pricing=ModelPricing(), mode=ExecutionMode.MOCK)
        )
        self.gateway.register_adapter(
            OpenAIProviderAdapter(api_key=None, pricing=ModelPricing(), mode=ExecutionMode.MOCK)
        )
        self.gateway.register_adapter(
            DeepSeekProviderAdapter(
                api_key=os.getenv("DEEPSEEK_API_KEY"),
                pricing=ModelPricing(),
                mode=ExecutionMode.MOCK,
            )
        )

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

    def execute_command(self, raw_command: str) -> dict[str, Any]:
        cmd = raw_command.strip()
        lowered = cmd.lower()

        if any(token in lowered for token in ("تدريب", "train", "شامل", "master")):
            training_out = self.trainer.run_full_training_campaign(project_id=self.project_id)
            return {
                "command": cmd,
                "action": "full_training_campaign",
                "mode": ExecutionMode.MOCK.value,
                "summary": {
                    "total_drills": training_out["total_drills"],
                    "gated_proposals_count": len(training_out["gated_proposals_awaiting_human"]),
                    "readiness": training_out["readiness_report"],
                },
            }

        if any(token in lowered for token in ("deepseek", "مفتوح", "open", "مزود", "provider")):
            target = "deepseek" if "deepseek" in lowered or "دبسيك" in cmd else "open_local_ollama"
            return {
                "command": cmd,
                "action": "open_provider_check",
                "provider_status": self.inspect_open_provider(target),
            }

        # مهمة عامة تُسند عبر المنسّق في وضع MOCK المجاني الآمن
        task_id = f"{self.project_id}_cmd_{len(self.memory.decisions) + 1}"
        run_res = self.orchestrator.run_task_prompt(
            project_id=self.project_id,
            task_id=task_id,
            prompt=cmd,
            task_type="architecture",
            preferred_providers=("deepseek", "gemini", "openai"),
            mode=ExecutionMode.MOCK,
        )
        return {
            "command": cmd,
            "action": "direct_task_dispatched",
            "task_id": task_id,
            "mode": ExecutionMode.MOCK.value,
            "result": run_res,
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
