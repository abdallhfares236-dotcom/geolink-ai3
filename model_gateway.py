from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request


def _clean_text(value: str | None) -> str:
    """تنظيف أي نص من أحرف التحكم والأسطر الجديدة والمسافات الزائدة."""
    if not value:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    return re.sub(r"\s+", " ", cleaned).strip().strip("'\"")


def _clean_url(value: str | None, fallback: str) -> str:
    """تنظيف الرابط وضمان خلوه من تنسيق ماركداون أو أحرف التحكم."""
    raw = _clean_text(value)
    md_match = re.search(r"\]\((https?://[^)\s]+)\)", raw)
    if md_match:
        raw = md_match.group(1)
    url_match = re.search(r"(https?://[^\s)\]>]+)", raw)
    candidate = (url_match.group(1) if url_match else raw).rstrip("/")
    return candidate if candidate.startswith(("http://", "https://")) else fallback.rstrip("/")


def _is_transient_error(err_text: str, status_code: int | None = None) -> bool:
    """تحديد ما إذا كان الخطأ مؤقتاً مثل HTTP 503 أو UNAVAILABLE أو ضغط الطلب أو المهلة."""
    if status_code in (429, 500, 502, 503, 504):
        return True
    upper = (err_text or "").upper()
    markers = (
        "503",
        "429",
        "502",
        "504",
        "UNAVAILABLE",
        "HIGH DEMAND",
        "OVERLOADED",
        "RATE LIMIT",
        "TIMEOUT",
        "TIMED OUT",
    )
    return any(m in upper for m in markers)


@dataclass
class ProviderConfig:
    name: str
    protocol: str  # "gemini" | "openai" | "anthropic"
    base_url: str
    default_model: str
    env_key: str


DEFAULT_PROVIDERS: dict[str, ProviderConfig] = {
    "gemini": ProviderConfig(
        name="Google Gemini",
        protocol="gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta",
        default_model="gemini-2.5-flash",
        env_key="GEMINI_API_KEY",
    ),
    "groq": ProviderConfig(
        name="Groq",
        protocol="openai",
        base_url="https://api.groq.com/openai/v1",
        default_model="llama-3.3-70b-versatile",
        env_key="GROQ_API_KEY",
    ),
    "openrouter": ProviderConfig(
        name="OpenRouter",
        protocol="openai",
        base_url="https://openrouter.ai/api/v1",
        default_model="meta-llama/llama-3.3-70b-instruct:free",
        env_key="OPENROUTER_API_KEY",
    ),
    "deepseek": ProviderConfig(
        name="DeepSeek",
        protocol="openai",
        base_url="https://api.deepseek.com",
        default_model="deepseek-chat",
        env_key="DEEPSEEK_API_KEY",
    ),
    "openai": ProviderConfig(
        name="GPT (OpenAI)",
        protocol="openai",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        env_key="OPENAI_API_KEY",
    ),
    "claude": ProviderConfig(
        name="Claude (Anthropic)",
        protocol="anthropic",
        base_url="https://api.anthropic.com/v1",
        default_model="claude-3-5-haiku-latest",
        env_key="ANTHROPIC_API_KEY",
    ),
}


def resolve_provider_key(provider_label: str) -> str:
    """تحويل اسم المزود المعروض في الواجهة إلى المفتاح القياسي للبوابة."""
    low = _clean_text(provider_label).lower()
    if "gemini" in low:
        return "gemini"
    if "groq" in low:
        return "groq"
    if "openrouter" in low:
        return "openrouter"
    if "deepseek" in low:
        return "deepseek"
    if "gpt" in low or "openai" in low:
        return "openai"
    if "claude" in low or "anthropic" in low:
        return "claude"
    return "gemini"


class ModelGateway:
    """بوابة موحّدة لإدارة النماذج مع التنظيف التلقائي وإعادة المحاولة والتبديل الاحتياطي."""

    def __init__(
        self,
        providers: dict[str, ProviderConfig] | None = None,
        timeout: int | float = 25.0,
        max_retries_per_provider: int = 3,
    ) -> None:
        self.providers = providers or DEFAULT_PROVIDERS
        self.timeout = max(5.0, float(timeout))
        self.max_retries_per_provider = max(1, int(max_retries_per_provider))

    def _get_api_key(self, provider_id: str, explicit_key: str | None = None) -> str:
        clean_explicit = _clean_text(explicit_key)
        if clean_explicit:
            return clean_explicit
        cfg = self.providers.get(provider_id)
        if not cfg:
            return ""
        return _clean_text(os.getenv(cfg.env_key, ""))

    def available_providers(self, primary_key: str | None = None, primary_id: str = "gemini") -> list[str]:
        """ترتيب المزودات الجاهزة بحيث يبدأ بالمزود المختار ثم بقية المزودات التي تملك مفاتيح."""
        ordered: list[str] = []
        if self._get_api_key(primary_id, primary_key):
            ordered.append(primary_id)
        for pid in self.providers:
            if pid not in ordered and self._get_api_key(pid):
                ordered.append(pid)
        return ordered

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        history: list[dict[str, str]] | None = None,
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        temperature: float = 0.25,
        enable_failover: bool = True,
        timeout: int | float | None = None,
        request_timeout: int | float | None = None,
    ) -> dict[str, Any]:
        """استدعاء موحّد يرجع قاموساً منظماً مع إعادة المحاولة والتبديل الاحتياطي عند 503."""
        raw_timeout = timeout if timeout is not None else request_timeout
        active_timeout = max(5.0, float(raw_timeout)) if raw_timeout is not None else self.timeout

        primary_id = resolve_provider_key(provider)
        candidates = (
            self.available_providers(primary_key=api_key, primary_id=primary_id)
            if enable_failover
            else ([primary_id] if self._get_api_key(primary_id, api_key) else [])
        )

        if not candidates:
            return {
                "ok": False,
                "text": "",
                "provider": primary_id,
                "model": _clean_text(model_name),
                "attempts": [],
                "error": "لا يوجد مفتاح API مفعّل لأي مزود.",
            }

        attempts_log: list[dict[str, Any]] = []

        for pid in candidates:
            cfg = self.providers[pid]
            active_key = self._get_api_key(pid, api_key if pid == primary_id else None)
            active_url = _clean_url(base_url if pid == primary_id else None, cfg.base_url)
            active_model = _clean_text(model_name if pid == primary_id else None) or cfg.default_model

            for retry in range(1, self.max_retries_per_provider + 1):
                start_ts = time.time()
                try:
                    if cfg.protocol == "gemini":
                        text = self._call_gemini(
                            prompt=prompt,
                            system_prompt=system_prompt,
                            history=history or [],
                            api_key=active_key,
                            base_url=active_url,
                            model=active_model,
                            temperature=temperature,
                            timeout=active_timeout,
                        )
                    elif cfg.protocol == "anthropic":
                        text = self._call_anthropic(
                            prompt=prompt,
                            system_prompt=system_prompt,
                            history=history or [],
                            api_key=active_key,
                            base_url=active_url,
                            model=active_model,
                            temperature=temperature,
                            timeout=active_timeout,
                        )
                    else:
                        text = self._call_openai_compatible(
                            prompt=prompt,
                            system_prompt=system_prompt,
                            history=history or [],
                            api_key=active_key,
                            base_url=active_url,
                            model=active_model,
                            temperature=temperature,
                            timeout=active_timeout,
                        )

                    clean_out = str(text or "").strip()
                    if not clean_out:
                        raise RuntimeError(f"استجابة فارغة من {cfg.name}.")

                    latency_ms = int((time.time() - start_ts) * 1000)
                    attempts_log.append(
                        {
                            "provider": pid,
                            "model": active_model,
                            "retry": retry,
                            "ok": True,
                            "latency_ms": latency_ms,
                        }
                    )
                    result: dict[str, Any] = {
                        "ok": True,
                        "text": clean_out,
                        "provider": pid,
                        "provider_name": cfg.name,
                        "model": active_model,
                        "latency_ms": latency_ms,
                        "attempts": attempts_log,
                        "attempts_count": len(attempts_log),
                    }
                    if pid != primary_id:
                        result["fallback_from"] = primary_id
                    return result

                except urllib.error.HTTPError as http_err:
                    err_body = http_err.read().decode("utf-8", errors="ignore")[:180]
                    err_msg = f"HTTP {http_err.code}: {err_body}"
                    attempts_log.append(
                        {
                            "provider": pid,
                            "model": active_model,
                            "retry": retry,
                            "ok": False,
                            "status_code": http_err.code,
                            "error": err_msg,
                        }
                    )
                    if _is_transient_error(err_msg, http_err.code) and retry < self.max_retries_per_provider:
                        time.sleep(min(4.0, 0.8 * retry))
                        continue
                    break

                except Exception as exc:
                    err_msg = str(exc)[:180]
                    attempts_log.append(
                        {
                            "provider": pid,
                            "model": active_model,
                            "retry": retry,
                            "ok": False,
                            "error": err_msg,
                        }
                    )
                    if _is_transient_error(err_msg, None) and retry < self.max_retries_per_provider:
                        time.sleep(min(4.0, 0.8 * retry))
                        continue
                    break

        last_err = attempts_log[-1]["error"] if attempts_log else "تعذّر الاتصال بجميع المزودات."
        return {
            "ok": False,
            "text": "",
            "provider": primary_id,
            "model": _clean_text(model_name),
            "attempts": attempts_log,
            "attempts_count": len(attempts_log),
            "error": last_err,
        }

    def _call_gemini(
        self,
        prompt: str,
        system_prompt: str,
        history: list[dict[str, str]],
        api_key: str,
        base_url: str,
        model: str,
        temperature: float,
        timeout: float,
    ) -> str:
        safe_model = urllib.parse.quote(model, safe="")
        safe_key = urllib.parse.quote(api_key, safe="")
        url = f"{base_url}/models/{safe_model}:generateContent?key={safe_key}"

        contents: list[dict[str, Any]] = []
        for msg in history[-6:]:
            role = "user" if msg.get("role") == "user" else "model"
            contents.append({"role": role, "parts": [{"text": str(msg.get("content", ""))}]})
        contents.append({"role": "user", "parts": [{"text": prompt}]})

        body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"temperature": float(temperature)},
        }
        if system_prompt.strip():
            body["systemInstruction"] = {"parts": [{"text": system_prompt.strip()}]}

        req = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            candidates = data.get("candidates") or []
            if not candidates:
                return ""
            parts = ((candidates[0].get("content") or {}).get("parts") or [])
            return "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))

    def _call_openai_compatible(
        self,
        prompt: str,
        system_prompt: str,
        history: list[dict[str, str]],
        api_key: str,
        base_url: str,
        model: str,
        temperature: float,
        timeout: float,
    ) -> str:
        url = f"{base_url}/chat/completions"
        messages: list[dict[str, str]] = []
        if system_prompt.strip():
            messages.append({"role": "system", "content": system_prompt.strip()})
        for msg in history[-6:]:
            role = "user" if msg.get("role") == "user" else "assistant"
            messages.append({"role": role, "content": str(msg.get("content", ""))})
        messages.append({"role": "user", "content": prompt})

        body = {
            "model": model,
            "messages": messages,
            "temperature": float(temperature),
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            choices = data.get("choices") or []
            if not choices:
                return ""
            return str(((choices[0].get("message") or {}).get("content")) or "")

    def _call_anthropic(
        self,
        prompt: str,
        system_prompt: str,
        history: list[dict[str, str]],
        api_key: str,
        base_url: str,
        model: str,
        temperature: float,
        timeout: float,
    ) -> str:
        url = f"{base_url}/messages"
        messages: list[dict[str, str]] = []
        for msg in history[-6:]:
            role = "user" if msg.get("role") == "user" else "assistant"
            messages.append({"role": role, "content": str(msg.get("content", ""))})
        messages.append({"role": "user", "content": prompt})

        body: dict[str, Any] = {
            "model": model,
            "max_tokens": 2048,
            "messages": messages,
            "temperature": float(temperature),
        }
        if system_prompt.strip():
            body["system"] = system_prompt.strip()

        req = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            blocks = data.get("content") or []
            return "".join(str(b.get("text", "")) for b in blocks if isinstance(b, dict))
