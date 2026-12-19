"""One-shot model calls initiated explicitly from the unified conversation.

This router never silently falls back between providers. Paid and free-only
providers require the explicit /ask-once command for each request. Every
credentialed request is limited to one HTTP attempt to avoid duplicate billing
after an ambiguous timeout.
"""
from __future__ import annotations

from typing import Any
from uuid import uuid4

from model_gateway import GeminiGateway, ModelGateway
from agent_protocol import AgentMessage, AgentModelTurn, AgentToolSpec
from provider_registry import ProviderPolicyError, ProviderRegistry


class ConversationModelRouter:
    """Policy-checked, provider-neutral text generation for chat commands."""

    def __init__(self, gateway: Any | None = None, registry: ProviderRegistry | None = None,
                 usage_ledger: Any | None = None):
        self.gateway = gateway if gateway is not None else ModelGateway()
        self.registry = registry if registry is not None else ProviderRegistry()
        self.usage_ledger = usage_ledger
        if not callable(getattr(self.gateway, "generate", None)):
            raise TypeError("gateway must expose generate")
        if not isinstance(self.registry, ProviderRegistry):
            raise TypeError("registry must be a ProviderRegistry")
        if usage_ledger is not None and not callable(getattr(usage_ledger, "record", None)):
            raise TypeError("usage_ledger must expose record")

    def generate_agent_step(
        self,
        *,
        provider: str,
        messages: list[AgentMessage],
        tools: list[AgentToolSpec] | None = None,
        model_name: str | None = None,
        mode: str = "متكيف",
        explicitly_approved: bool = False,
    ) -> dict[str, Any]:
        """Authorize one provider-specific agent turn before any network access."""
        if not isinstance(explicitly_approved, bool):
            return {"ok": False, "error": "حالة الموافقة غير صالحة."}
        selected = provider.strip().lower() if isinstance(provider, str) else ""
        if selected not in self.supported_providers():
            return {"ok": False, "error": "مزود غير مدعوم لمسار الوكلاء."}
        if selected in {"mock", "local", "offline"}:
            generate = getattr(self.gateway, "generate_agent_step", None)
            if not callable(generate):
                return {"ok": False, "error": "بوابة النموذج لا تدعم بروتوكول الوكلاء."}
            try:
                turn = generate(
                    provider=selected, messages=messages, tools=None,
                    model_name=model_name, system_prompt="", explicitly_approved=False,
                )
            except Exception as exc:
                return {"ok": False, "error": f"فشل المحاكي المحلي ({type(exc).__name__})."}
            if not isinstance(turn, AgentModelTurn):
                return {"ok": False, "error": "استجابة المحاكي لا تطابق بروتوكول الوكلاء."}
            return {
                "ok": True, "turn": turn, "provider": selected,
                "model": model_name or selected, "usage_recorded": False,
            }

        capability = self.registry.get(selected)
        if capability is not None and capability.billing_mode == "paid":
            return {
                "ok": False,
                "error": (
                    "استدلال الوكلاء المدفوع مغلق حتى يتوفر حارس ميزانية موثوق "
                    "وأسعار قابلة للتحقق وحد إنفاق قابل للفرض."
                ),
                "provider": selected,
            }
        try:
            capability = self.registry.select(
                selected,
                allowed_providers=(selected,),
                allow_paid_calls=False,
                allow_free_calls=explicitly_approved,
                model_name=model_name,
            )
        except ProviderPolicyError as exc:
            return {"ok": False, "error": str(exc), "provider": selected}

        generate = getattr(self.gateway, "generate_agent_step", None)
        if not callable(generate):
            return {"ok": False, "error": "بوابة النموذج لا تدعم بروتوكول الوكلاء."}
        profile = GeminiGateway.MODE_PROFILES.get(mode, GeminiGateway.MODE_PROFILES["متكيف"])
        system_prompt = str(profile.get("instruction") or "")
        try:
            turn = generate(
                provider=selected,
                messages=messages,
                tools=tools,
                model_name=model_name or capability.default_model,
                system_prompt=system_prompt,
                explicitly_approved=explicitly_approved,
            )
        except Exception as exc:
            return {
                "ok": False,
                "error": f"فشل استدعاء الوكيل عبر المزود ({type(exc).__name__}).",
                "provider": selected,
                "attempts": 1,
            }
        if not isinstance(turn, AgentModelTurn):
            return {"ok": False, "error": "أعاد المزود استجابة لا تطابق بروتوكول الوكلاء."}

        usage_recorded = None
        if self.usage_ledger is not None:
            try:
                usage_recorded = self.usage_ledger.record(
                    event_id=f"agent-{uuid4().hex}",
                    provider=selected,
                    model=model_name or capability.default_model,
                    input_tokens=turn.usage.get("input_tokens"),
                    output_tokens=turn.usage.get("output_tokens"),
                    total_tokens=turn.usage.get("total_tokens"),
                    latency_ms=None,
                    is_mock=selected in {"mock", "local", "offline"},
                )
            except Exception:
                usage_recorded = False
        return {
            "ok": True,
            "turn": turn,
            "provider": selected,
            "model": model_name or capability.default_model,
            "usage_recorded": usage_recorded is not None and usage_recorded is not False,
        }


    def supported_providers(self) -> tuple[str, ...]:
        supported = set(getattr(self.gateway, "PROVIDER_DEFAULTS", {}).keys())
        supported.update({"mock", "local", "offline"})
        return tuple(sorted(
            item.provider_id for item in self.registry.list_capabilities()
            if item.provider_id in supported
        ))

    def generate_once(
        self,
        *,
        provider: str,
        prompt: str,
        model_name: str | None = None,
        explicitly_approved: bool = False,
    ) -> dict[str, Any]:
        """Perform exactly one authorized request, or fail before network access."""
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 20000:
            return {"ok": False, "error": "نص الطلب مطلوب وبحد أقصى 20000 حرف."}
        if not isinstance(explicitly_approved, bool):
            return {"ok": False, "error": "حالة الموافقة غير صالحة."}
        selected = (provider or "").strip().lower() if isinstance(provider, str) else ""
        if selected not in self.supported_providers():
            return {"ok": False, "error": "مزود غير مدعوم في مسار المحادثة."}
        capability = self.registry.get(selected)
        if capability is not None and capability.billing_mode == "paid":
            return {
                "ok": False,
                "error": (
                    "الاستدلال المدفوع مغلق افتراضياً. لا يوجد حالياً كتالوج أسعار موثّق "
                    "وسقف تكلفة قابل للفرض قبل الإرسال؛ لذلك لا تكفي موافقة الأمر وحدها."
                ),
                "provider": selected,
            }
        try:
            capability = self.registry.select(
                selected,
                allowed_providers=(selected,),
                allow_paid_calls=explicitly_approved,
                allow_free_calls=explicitly_approved,
                model_name=model_name,
            )
        except ProviderPolicyError as exc:
            return {"ok": False, "error": str(exc), "provider": selected}
        kwargs: dict[str, Any] = {
            "provider": capability.provider_id,
            "prompt": prompt.strip(),
            "system_prompt": (
                "You are GeoLink AI, an assistant inside a unified multi-agent institution. "
                "Answer accurately. Do not claim that tools, external actions, or background "
                "tasks ran unless the user-facing system confirms them."
            ),
            "temperature": 0.2,
        }
        if model_name:
            kwargs["model_name"] = model_name
        # Credentialed requests are not retried automatically: a timeout can have
        # an ambiguous billing outcome even if the client did not receive a response.
        if capability.requires_credential:
            kwargs["max_retries"] = 1
        try:
            result = self.gateway.generate(**kwargs)
        except Exception as exc:
            return {"ok": False, "error": f"فشل طلب النموذج ({type(exc).__name__}).",
                    "provider": selected, "attempts": 1}
        if not isinstance(result, dict) or result.get("ok") is not True:
            return {"ok": False, "error": "تعذر إكمال طلب النموذج.", "provider": selected,
                    "attempts": 1}
        text = result.get("text")
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error": "أعاد المزود استجابة فارغة.", "provider": selected,
                    "attempts": 1}
        usage_recorded = None
        if self.usage_ledger is not None:
            try:
                usage_recorded = self.usage_ledger.record(
                    event_id=f"chat-{uuid4().hex}",
                    provider=selected,
                    model=result.get("model") or model_name,
                    input_tokens=result.get("input_tokens"),
                    output_tokens=result.get("output_tokens"),
                    total_tokens=result.get("total_tokens"),
                    latency_ms=result.get("total_latency_ms", result.get("latency_ms")),
                    is_mock=result.get("is_mock") is True,
                )
            except Exception:
                usage_recorded = False
        return {
            "ok": True,
            "text": text.strip(),
            "provider": selected,
            "model": result.get("model") or model_name,
            "is_mock": result.get("is_mock") is True,
            "attempts": result.get("attempts", 0),
            "input_tokens": result.get("input_tokens"),
            "output_tokens": result.get("output_tokens"),
            "total_tokens": result.get("total_tokens"),
            "latency_ms": result.get("total_latency_ms", result.get("latency_ms")),
            "notice": result.get("notice"),
            "usage_recorded": usage_recorded is not None and usage_recorded is not False,
        }


class ConversationAgentGateway:
    """AgentModelGateway adapter bound to one explicitly selected provider/model."""

    MODE_PROFILES = GeminiGateway.MODE_PROFILES

    def __init__(
        self,
        router: ConversationModelRouter,
        provider: str,
        model_name: str | None = None,
        explicitly_approved: bool = False,
    ) -> None:
        self.router = router
        self.provider = provider
        self.model_name = model_name
        self.explicitly_approved = explicitly_approved

    def generate_agent_step(
        self,
        messages: list[AgentMessage],
        tools: list[AgentToolSpec] | None = None,
        mode: str = "متكيف",
    ) -> AgentModelTurn:
        result = self.router.generate_agent_step(
            provider=self.provider,
            model_name=self.model_name,
            messages=messages,
            tools=tools,
            mode=mode,
            explicitly_approved=self.explicitly_approved,
        )
        if result.get("ok") is not True:
            raise RuntimeError(result.get("error") or "Agent provider request was denied.")
        return result["turn"]
