"""Optional Ollama adapter for models served on the same machine.

This adapter intentionally permits only loopback HTTP endpoints. It does not
download models, start Ollama, or make a cloud request.
"""
from __future__ import annotations

import http.client
import json
import math
import os
import time
from urllib.parse import urlsplit


class OllamaGateway:
    """OpenAI-independent, zero-API-key bridge to a local Ollama server."""

    def __init__(self, base_url: str | None = None, model_name: str | None = None,
                 timeout: float = 60.0, max_response_bytes: int = 1_000_000) -> None:
        self.base_url = (base_url or os.getenv("OLLAMA_BASE_URL") or "http://127.0.0.1:11434").rstrip("/")
        self.model_name = model_name or os.getenv("OLLAMA_MODEL") or "llama3.2"
        self.timeout = max(1.0, min(float(timeout), 300.0))
        self.max_response_bytes = max(1024, min(int(max_response_bytes), 4_000_000))
        self._host, self._port = self._validate_endpoint(self.base_url)

    @staticmethod
    def _validate_endpoint(value: str) -> tuple[str, int]:
        parsed = urlsplit(value)
        if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
                or parsed.username or parsed.password or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment):
            raise ValueError("Ollama endpoint must be a plain HTTP loopback URL")
        try:
            port = parsed.port or 11434
        except ValueError as exc:
            raise ValueError("Ollama endpoint port is invalid") from exc
        return parsed.hostname, port

    def inspect(self) -> dict[str, object]:
        """Read local Ollama model tags; never starts a service or downloads weights."""
        connection = http.client.HTTPConnection(self._host, self._port, timeout=min(self.timeout, 10.0))
        try:
            connection.request("GET", "/api/tags", headers={"Accept": "application/json"})
            response = connection.getresponse()
            raw = response.read(self.max_response_bytes + 1)
            if len(raw) > self.max_response_bytes:
                return {"available": False, "models": [], "error": "response_too_large"}
            if response.status != 200:
                return {"available": False, "models": [], "error": f"http_{response.status}"}
            data = json.loads(raw.decode("utf-8"))
            raw_models = data.get("models") if isinstance(data, dict) else None
            if not isinstance(raw_models, list):
                return {"available": False, "models": [], "error": "invalid_response"}
            models: list[str] = []
            for item in raw_models[:100]:
                if isinstance(item, dict):
                    name = item.get("name")
                    if isinstance(name, str) and name.strip():
                        models.append(name[:200])
            return {"available": True, "models": models, "model_count": len(models)}
        except (OSError, http.client.HTTPException, TimeoutError):
            return {"available": False, "models": [], "error": "service_unreachable"}
        except (ValueError, TypeError):
            return {"available": False, "models": [], "error": "invalid_response"}
        finally:
            connection.close()

    def generate(self, *, prompt: str, system_prompt: str = "", provider: str = "ollama",
                 temperature: float = 0.2, model_name: str | None = None,
                 timeout: float | None = None, **_ignored: object) -> dict[str, object]:
        if provider != "ollama":
            return {"ok": False, "provider": "ollama", "retryable": False,
                    "error": "OllamaGateway accepts only provider='ollama'."}
        if not isinstance(prompt, str) or not prompt.strip() or not isinstance(system_prompt, str):
            return {"ok": False, "provider": "ollama", "retryable": False,
                    "error": "Invalid prompt contract."}
        if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not math.isfinite(float(temperature)):
            return {"ok": False, "provider": "ollama", "retryable": False,
                    "error": "Invalid temperature."}
        body = {"model": model_name or self.model_name, "stream": False,
                "messages": ([{"role": "system", "content": system_prompt}] if system_prompt else [])
                            + [{"role": "user", "content": prompt}],
                "options": {"temperature": max(0.0, min(float(temperature), 2.0))}}
        connection = http.client.HTTPConnection(self._host, self._port,
            timeout=max(1.0, min(float(timeout or self.timeout), 300.0)))
        started = time.perf_counter()
        try:
            connection.request("POST", "/api/chat",
                body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            raw = response.read(self.max_response_bytes + 1)
            if len(raw) > self.max_response_bytes:
                return {"ok": False, "provider": "ollama", "retryable": False,
                        "error": "Ollama response exceeded configured size limit."}
            if response.status != 200:
                return {"ok": False, "provider": "ollama",
                        "retryable": response.status in (408, 429, 500, 502, 503, 504),
                        "error": f"Ollama returned HTTP {response.status}."}
            data = json.loads(raw.decode("utf-8"))
            message = data.get("message") if isinstance(data, dict) else None
            text = message.get("content") if isinstance(message, dict) else None
            if not isinstance(text, str) or not text.strip():
                return {"ok": False, "provider": "ollama", "retryable": False,
                        "error": "Ollama returned an empty response."}
            result: dict[str, object] = {
                "ok": True, "text": text, "provider": "ollama",
                "model": data.get("model", body["model"]),
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "is_mock": False,
            }
            prompt_tokens, output_tokens = data.get("prompt_eval_count"), data.get("eval_count")
            if isinstance(prompt_tokens, int) and not isinstance(prompt_tokens, bool) and prompt_tokens >= 0:
                result["input_tokens"] = prompt_tokens
            if isinstance(output_tokens, int) and not isinstance(output_tokens, bool) and output_tokens >= 0:
                result["output_tokens"] = output_tokens
            if "input_tokens" in result and "output_tokens" in result:
                result["total_tokens"] = result["input_tokens"] + result["output_tokens"]
            return result
        except (OSError, http.client.HTTPException, TimeoutError):
            return {"ok": False, "provider": "ollama", "retryable": True,
                    "error": "Could not reach the local Ollama service."}
        except (ValueError, TypeError):
            return {"ok": False, "provider": "ollama", "retryable": False,
                    "error": "Ollama returned an invalid response."}
        finally:
            connection.close()
