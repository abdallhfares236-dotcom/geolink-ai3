"""One-shot model calls initiated explicitly from the unified conversation.

This router never silently falls back between providers. Paid and free-only
providers require the explicit /ask-once command for each request. Every
credentialed request is limited to one HTTP attempt to avoid duplicate billing
after an ambiguous timeout.
"""
from __future__ import annotations

from typing import Any
from uuid import uuid4

from model_gateway import ModelGateway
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
