import os
from typing import Any, Callable, Dict, List, Optional
from google import genai
from google.genai import types


class GeminiGateway:
    """
    بوابة موحدة للتواصل مع واجهة google-genai وإدارة أوضاع التفكير والاستدعاء.
    """

    MODE_PROFILES: Dict[str, Dict[str, Any]] = {
        "متكيف": {
            "thinking_budget": 1024,
            "instruction": (
                "أنت GeoLink AI، مساعد تقني وهندسي عملي. أجب بوضوح ودقة مع استخدام الأدوات "
                "عند الحاجة للبيانات الحية أو الحسابات."
            ),
        },
        "تحليل أعمق": {
            "thinking_budget": 4096,
            "instruction": (
                "أنت GeoLink AI في وضع التحليل الأعمق. حلّل المعطيات خطوة بخطوة، "
                "تحقق من الفرضيات عبر الأدوات، واذكر النتائج والأدلة بوضوح."
            ),
        },
        "برمجة ومهام معقدة": {
            "thinking_budget": 4096,
            "instruction": (
                "أنت GeoLink AI في وضع البرمجة والمهام المعقدة. قدّم حلولاً قابلة للتنفيذ "
                "ومنظمة، وراعِ معالجة الأخطاء والحالات الحدية."
            ),
        },
        "تخطيط ومهام طويلة": {
            "thinking_budget": 2048,
            "instruction": (
                "أنت GeoLink AI في وضع التخطيط والمهام طويلة الأمد. قسّم العمل إلى خطوات "
                "واضحة قابلة للتحقق واستعن بالأدوات لإنجاز كل خطوة بدقة."
            ),
        },
    }

    def __init__(
        self,
        model_name: str = "gemini-3.5-flash-lite",
        api_key: Optional[str] = None,
    ):
        self.model_name = model_name
        resolved_key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()
        self.client = genai.Client(api_key=resolved_key) if resolved_key else genai.Client()

    def build_config(
        self,
        tools: Optional[List[Callable[..., Any]]] = None,
        mode: str = "متكيف",
    ) -> types.GenerateContentConfig:
        """يبني إعدادات التوليد والأدوات للوضع المحدد."""
        profile = self.MODE_PROFILES.get(mode, self.MODE_PROFILES["متكيف"])
        thinking_budget = int(profile.get("thinking_budget", 1024))
        system_instruction = str(profile.get("instruction", ""))

        config_kwargs: Dict[str, Any] = {
            "system_instruction": system_instruction,
            "thinking_config": types.ThinkingConfig(thinking_budget=thinking_budget),
        }
        if tools:
            config_kwargs["tools"] = tools

        return types.GenerateContentConfig(**config_kwargs)

    def generate_step(
        self,
        contents: List[types.Content],
        tools: Optional[List[Callable[..., Any]]] = None,
        mode: str = "متكيف",
    ) -> Any:
        """ينفّذ خطوة توليد واحدة ويعيد كائن الاستجابة الخام."""
        cfg = self.build_config(tools=tools, mode=mode)
        return self.client.models.generate_content(
            model=self.model_name,
            contents=contents,
            config=cfg,
        )
