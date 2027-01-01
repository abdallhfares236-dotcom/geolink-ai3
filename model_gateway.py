import json
import os
import urllib.request
from uuid import uuid4
from typing import Any, Callable, Dict, List, Optional
from google import genai
from google.genai import types

from agent_protocol import AgentMessage, AgentModelTurn, AgentToolCall, AgentToolSpec


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject provider redirects so credentials never follow a changed destination."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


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

    @staticmethod
    def _gemini_compatible_schema(value: Any) -> Any:
        """Remove JSON Schema keywords not supported by Gemini's OpenAPI subset."""
        if isinstance(value, dict):
            return {
                key: GeminiGateway._gemini_compatible_schema(item)
                for key, item in value.items()
                if key != "additionalProperties"
            }
        if isinstance(value, (list, tuple)):
            return [GeminiGateway._gemini_compatible_schema(item) for item in value]
        return value

    @staticmethod
    def _agent_messages_to_contents(messages: List[AgentMessage]) -> List[types.Content]:
        contents: List[types.Content] = []
        pending_tool_results: List[AgentMessage] = []

        def flush_tool_results() -> None:
            if not pending_tool_results:
                return
            parts: List[types.Part] = []
            for message in pending_tool_results:
                try:
                    output = json.loads(message.content) if message.content else {}
                except (TypeError, ValueError):
                    output = {"text": str(message.content)}
                parts.append(types.Part.from_function_response(
                    name=message.name or "unknown_tool",
                    response={"output": output},
                ))
            contents.append(types.Content(role="user", parts=parts))
            pending_tool_results.clear()

        for message in messages:
            if message.role == "tool":
                pending_tool_results.append(message)
                continue
            flush_tool_results()
            if message.role not in {"user", "assistant"}:
                continue
            parts: List[types.Part] = []
            if message.content:
                parts.append(types.Part.from_text(text=message.content))
            if message.role == "assistant":
                for call in message.tool_calls:
                    parts.append(types.Part.from_function_call(
                        name=call.name, args=dict(call.arguments),
                    ))
                role = "model"
            else:
                role = "user"
            if parts:
                contents.append(types.Content(role=role, parts=parts))
        flush_tool_results()
        return contents

    def generate_agent_step(
        self,
        messages: List[AgentMessage],
        tools: Optional[List[AgentToolSpec]] = None,
        mode: str = "متكيف",
    ) -> AgentModelTurn:
        """Implement the provider-neutral contract; tool proposals return to GeoLink for authorization."""
        contents = self._agent_messages_to_contents(messages)
        cfg = self.build_config(tools=tools, mode=mode)
        response = self.client.models.generate_content(
            model=self.model_name,
            contents=contents,
            config=cfg,
        )

        raw_calls = []
        try:
            raw_calls = list(getattr(response, "function_calls", None) or [])
        except Exception:
            raw_calls = []
        if not raw_calls:
            for candidate in getattr(response, "candidates", None) or []:
                content = getattr(candidate, "content", None)
                for part in getattr(content, "parts", None) or []:
                    call = getattr(part, "function_call", None)
                    if call is not None:
                        raw_calls.append(call)

        calls = tuple(
            AgentToolCall(
                id=str(getattr(call, "id", None) or uuid4()),
                name=str(getattr(call, "name", "") or ""),
                arguments=dict(getattr(call, "args", None) or {}),
            )
            for call in raw_calls
        )
        try:
            content_text = str(getattr(response, "text", None) or "").strip()
        except Exception:
            content_text = ""
        finish_reason = None
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            finish_reason = str(getattr(candidates[0], "finish_reason", "") or "") or None
        usage = {}
        metadata = getattr(response, "usage_metadata", None)
        if metadata is not None:
            for target, source in (
                ("input_tokens", "prompt_token_count"),
                ("output_tokens", "candidates_token_count"),
                ("total_tokens", "total_token_count"),
            ):
                value = getattr(metadata, source, None)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    usage[target] = value
        return AgentModelTurn(
            content=content_text,
            tool_calls=calls,
            finish_reason=finish_reason,
            usage=usage,
            provider_payload=None,
        )

    def build_config(
        self,
        tools: Optional[List[Callable[..., Any] | AgentToolSpec]] = None,
        mode: str = "متكيف",
    ) -> types.GenerateContentConfig:
        """Build a Gemini request config from reviewed protocol tool specs."""
        profile = self.MODE_PROFILES.get(mode, self.MODE_PROFILES["متكيف"])
        thinking_budget = int(profile.get("thinking_budget", 1024))
        system_instruction = str(profile.get("instruction", ""))

        config_kwargs: Dict[str, Any] = {
            "system_instruction": system_instruction,
            "thinking_config": types.ThinkingConfig(thinking_budget=thinking_budget),
        }
        if tools:
            if isinstance(tools[0], AgentToolSpec):
                declarations = [
                    types.FunctionDeclaration(
                        name=tool.name,
                        description=tool.description,
                        parameters_json_schema=self._gemini_compatible_schema(dict(tool.input_schema)),
                    )
                    for tool in tools
                ]
                config_kwargs["tools"] = [types.Tool(function_declarations=declarations)]
            else:
                # Compatibility path for direct callers; execution remains manual.
                config_kwargs["tools"] = tools
            config_kwargs["automatic_function_calling"] = (
                types.AutomaticFunctionCallingConfig(disable=True)
            )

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



class ModelGateway:
    """واجهة توافق موحدة لمهام GeoLink؛ تعمل محلياً دون مفاتيح وتدعم مزودات HTTPS المعروفة."""

    PROVIDER_DEFAULTS = {
        "gemini": ("gemini-2.5-flash", "https://generativelanguage.googleapis.com"),
        "openai": ("gpt-4o-mini", "https://api.openai.com"),
        "anthropic": ("claude-sonnet-4-5-20250929", "https://api.anthropic.com"),
        "huggingface": ("meta-llama/Llama-3.3-70B-Instruct", "https://router.huggingface.co"),
        "groq": ("llama-3.3-70b-versatile", "https://api.groq.com"),
        "deepseek": ("deepseek-chat", "https://api.deepseek.com"),
        "openrouter": ("explicit-model:free", "https://openrouter.ai/api"),
    }

    def __init__(self, default_timeout: float = 25.0, default_max_retries: int = 3,
                 backoff_base: float = 0.2, max_response_bytes: int = 1_000_000):
        self.default_timeout = max(3.0, min(float(default_timeout), 60.0))
        self.default_max_retries = max(1, min(int(default_max_retries), 5))
        self.backoff_base = max(0.0, min(float(backoff_base), 2.0))
        self.max_response_bytes = max(1024, min(int(max_response_bytes), 4_000_000))
        self.providers = list(self.PROVIDER_DEFAULTS)
        self.available_providers = list(self.PROVIDER_DEFAULTS)
        self.clients = {}
        self.provider_configs = {}

    @staticmethod
    def _provider_key(provider: str, explicit_key: str | None) -> str:
        if explicit_key and explicit_key.strip():
            return explicit_key.strip()
        env_names = {
            "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
            "openai": ("OPENAI_API_KEY",),
            "anthropic": ("ANTHROPIC_API_KEY",),
            "huggingface": ("HF_TOKEN", "HUGGINGFACEHUB_API_TOKEN"),
            "groq": ("GROQ_API_KEY",),
            "deepseek": ("DEEPSEEK_API_KEY",),
            "openrouter": ("OPENROUTER_API_KEY",),
        }
        for env_name in env_names.get(provider, ()):
            value = os.getenv(env_name, "").strip()
            if value:
                return value
        return ""

    @staticmethod
    def _extract_text(provider: str, payload: dict[str, Any]) -> str:
        if provider == "anthropic":
            blocks = payload.get("content") or []
            return "".join(
                str(block.get("text") or "")
                for block in blocks
                if isinstance(block, dict) and block.get("type") == "text"
            )
        if provider == "gemini":
            candidates = payload.get("candidates") or []
            if not candidates:
                return ""
            content = candidates[0].get("content") or {}
            parts = content.get("parts") or []
            return "".join(str(part.get("text") or "") for part in parts if isinstance(part, dict))
        choices = payload.get("choices") or []
        if not choices:
            return ""
        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "".join(str(item.get("text") or "") for item in content if isinstance(item, dict))
        return ""

    @staticmethod
    def _extract_usage(provider: str, payload: dict[str, Any]) -> dict[str, int]:
        """Normalize only documented token counters; absent counters stay absent."""
        usage = payload.get("usageMetadata") if provider == "gemini" else payload.get("usage")
        if not isinstance(usage, dict):
            return {}
        if provider == "anthropic":
            names = {"input_tokens": "input_tokens", "output_tokens": "output_tokens"}
        elif provider == "gemini":
            names = {
                "input_tokens": "promptTokenCount",
                "output_tokens": "candidatesTokenCount",
                "total_tokens": "totalTokenCount",
            }
        else:
            names = {
                "input_tokens": "prompt_tokens",
                "output_tokens": "completion_tokens",
                "total_tokens": "total_tokens",
            }
        result: dict[str, int] = {}
        for target, source in names.items():
            value = usage.get(source)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                result[target] = value
        if "total_tokens" not in result and "input_tokens" in result and "output_tokens" in result:
            result["total_tokens"] = result["input_tokens"] + result["output_tokens"]
        return result

    def _request_provider(self, *, provider: str, api_key: str, prompt: str,
                          system_prompt: str, model_name: str | None,
                          temperature: float, timeout: float) -> dict[str, Any]:
        import json
        import time
        import urllib.error
        import urllib.parse
        import urllib.request

        default_model, base_url = self.PROVIDER_DEFAULTS[provider]
        model = (model_name or default_model).strip()
        if provider == "gemini":
            # Keep credentials out of URLs, query strings, proxy logs, and traces.
            url = f"{base_url}/v1beta/models/{urllib.parse.quote(model, safe='')}:generateContent"
            body: dict[str, Any] = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": max(0.0, min(float(temperature), 2.0))},
            }
            if system_prompt:
                body["systemInstruction"] = {"parts": [{"text": system_prompt}]}
            headers = {
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            }
        elif provider == "anthropic":
            url = f"{base_url}/v1/messages"
            body = {
                "model": model,
                "max_tokens": 1024,
                "messages": [{"role": "user", "content": prompt}],
            }
            if system_prompt:
                body["system"] = system_prompt
            headers = {
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2026-10-21",
            }
        else:
            url = f"{base_url}/v1/chat/completions"
            messages = ([{"role": "system", "content": system_prompt}] if system_prompt else [])
            messages.append({"role": "user", "content": prompt})
            body = {
                "model": model, "messages": messages,
                "temperature": max(0.0, min(float(temperature), 2.0)),
            }
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}

        parsed_url = urllib.parse.urlparse(url)
        allowed_host = urllib.parse.urlparse(base_url).hostname
        if parsed_url.scheme != "https" or parsed_url.hostname != allowed_host:
            return {"ok": False, "error": "رفض عنوان مزود غير موثوق.", "retryable": False}

        request = urllib.request.Request(
            url=url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers, method="POST",
        )
        started = time.perf_counter()
        try:
            opener = urllib.request.build_opener(_NoRedirectHandler())
            with opener.open(request, timeout=timeout) as response:
                try:
                    raw = response.read(self.max_response_bytes + 1)
                except TypeError:
                    raw = response.read()
            if len(raw) > self.max_response_bytes:
                return {"ok": False, "error": "تجاوز رد النموذج الحد الأقصى المسموح للحجم.", "retryable": False}
            data = json.loads(raw.decode("utf-8")) if raw else {}
            text = self._extract_text(provider, data)
            if not text.strip():
                return {"ok": False, "error": "أعاد مزود النموذج استجابة بلا نص.", "retryable": False}
            usage = self._extract_usage(provider, data)
            return {
                "ok": True, "text": text, "provider": provider, "model": model,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "is_mock": False, **usage,
            }
        except urllib.error.HTTPError as exc:
            retryable = exc.code in (408, 429, 500, 502, 503, 504)
            return {"ok": False, "error": f"خطأ من مزود النموذج HTTP {exc.code}.",
                    "status_code": exc.code, "retryable": retryable}
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return {"ok": False, "error": f"تعذر الاتصال بمزود النموذج: {type(exc).__name__}.",
                    "retryable": True}
        except (ValueError, TypeError) as exc:
            return {"ok": False, "error": f"تعذر تحليل استجابة مزود النموذج: {type(exc).__name__}.",
                    "retryable": False}

    def generate(self, *, prompt: str, system_prompt: str = "", provider: str = "gemini",
                 api_key: str | None = None, base_url: str | None = None,
                 model_name: str | None = None, temperature: float = 0.2,
                 timeout: float | None = None, request_timeout: float | None = None,
                 max_retries: int | None = None) -> dict[str, Any]:
        """توليد موحد يعيد قاموساً ثابت البنية، مع Mock افتراضي عند غياب المفتاح."""
        import time

        # Validate the public request contract before selecting a provider or touching the network.
        if not isinstance(provider, str) or not provider.strip():
            return {"ok": False, "error": "يجب تحديد اسم مزود صالح.", "provider": None,
                    "attempts": 0, "retryable": False}
        selected = provider.strip().lower()
        if not isinstance(prompt, str) or not prompt.strip():
            return {"ok": False, "error": "يجب أن يكون prompt نصاً غير فارغ.",
                    "provider": selected, "attempts": 0, "retryable": False}
        if not isinstance(system_prompt, str):
            return {"ok": False, "error": "يجب أن يكون system_prompt نصاً.",
                    "provider": selected, "attempts": 0, "retryable": False}
        if model_name is not None and (
            not isinstance(model_name, str) or not model_name.strip()
            or len(model_name) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in model_name)
        ):
            return {"ok": False, "error": "اسم النموذج غير صالح.",
                    "provider": selected, "attempts": 0, "retryable": False}
        if isinstance(temperature, bool) or not isinstance(temperature, (int, float)):
            return {"ok": False, "error": "temperature يجب أن تكون رقماً بين 0 و2.",
                    "provider": selected, "attempts": 0, "retryable": False}
        import math
        if not math.isfinite(float(temperature)):
            return {"ok": False, "error": "temperature يجب أن تكون قيمة رقمية منتهية.",
                    "provider": selected, "attempts": 0, "retryable": False}
        requested_timeout = timeout if timeout is not None else request_timeout
        if requested_timeout is not None and (
            isinstance(requested_timeout, bool)
            or not isinstance(requested_timeout, (int, float))
            or not math.isfinite(float(requested_timeout))
        ):
            return {"ok": False, "error": "timeout يجب أن يكون رقماً منتهياً.",
                    "provider": selected, "attempts": 0, "retryable": False}
        if max_retries is not None and (
            not isinstance(max_retries, int) or isinstance(max_retries, bool)
            or not 1 <= max_retries <= 5
        ):
            return {"ok": False, "error": "max_retries يجب أن يكون عدداً صحيحاً بين 1 و5.",
                    "provider": selected, "attempts": 0, "retryable": False}

        if selected in ("mock", "local", "offline"):
            return {"ok": True, "text": f"[MOCK:{selected}] {prompt}", "provider": selected,
                    "model": model_name or "mock-model", "attempts": 0, "is_mock": True}
        if selected not in self.PROVIDER_DEFAULTS:
            return {"ok": False, "error": f"مزود غير مدعوم: {selected}",
                    "provider": selected, "attempts": 0, "retryable": False}
        if selected == "openrouter" and (
            model_name is None or not model_name.strip().endswith(":free")
            or model_name.strip() == "explicit-model:free"
        ):
            return {"ok": False, "error": "OpenRouter requires an explicit free-only model ID ending in :free.",
                    "provider": selected, "attempts": 0, "retryable": False}

        _, canonical_base_url = self.PROVIDER_DEFAULTS[selected]
        if base_url is not None:
            supplied = str(base_url).strip().rstrip("/")
            canonical = canonical_base_url.rstrip("/")
            if supplied != canonical:
                return {
                    "ok": False,
                    "error": "رُفض عنوان base_url؛ يجب استخدام عنوان المزود الرسمي فقط.",
                    "provider": selected,
                    "attempts": 0,
                    "retryable": False,
                }

        key = self._provider_key(selected, api_key)
        if not key:
            if selected == "openrouter":
                return {
                    "ok": False, "error": "OpenRouter credential is not configured.",
                    "provider": selected, "model": model_name,
                    "attempts": 0, "retryable": False,
                }
            return {
                "ok": True, "text": f"[MOCK:{selected}] {prompt}", "provider": selected,
                "model": model_name or self.PROVIDER_DEFAULTS[selected][0],
                "attempts": 0, "is_mock": True,
                "notice": "لم يُضبط مفتاح API؛ استُخدم وضع المحاكاة المحلي.",
            }

        safe_timeout = max(3.0, min(float(requested_timeout if requested_timeout is not None else self.default_timeout), 60.0))
        attempts_limit = max(1, min(max_retries if max_retries is not None else self.default_max_retries, 5))
        started = time.perf_counter()
        last: dict[str, Any] = {}
        for attempt in range(1, attempts_limit + 1):
            last = self._request_provider(
                provider=selected, api_key=key, prompt=str(prompt),
                system_prompt=str(system_prompt or ""), model_name=model_name,
                temperature=temperature, timeout=safe_timeout,
            )
            if last.get("ok"):
                last["attempts"] = attempt
                last["total_latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
                return last
            if not last.get("retryable") or attempt >= attempts_limit:
                break
            time.sleep(min(self.backoff_base * (2 ** (attempt - 1)), 1.0))

        # No implicit cross-provider fallback: the task-scoped approval and budget
        # apply only to the explicitly selected provider/model.
        return {
            "ok": False, "error": last.get("error", "فشل استدعاء مزود النموذج."),
            "provider": selected, "model": model_name or self.PROVIDER_DEFAULTS[selected][0],
            "attempts": attempts_limit if last else 0,
            "status_code": last.get("status_code"), "retryable": bool(last.get("retryable")),
        }
