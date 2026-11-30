from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable


def utc_now_ts() -> float:
    return time.time()


def new_id(prefix: str = "id") -> str:
    seed = f"{prefix}:{time.time_ns()}:{random.random()}".encode("utf-8")
    return f"{prefix}_{hashlib.sha256(seed).hexdigest()[:12]}"


class ExecutionMode(str, Enum):
    MOCK = "mock"
    LIVE = "live"


class TaskStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"


class ErrorCode(str, Enum):
    VALIDATION_ERROR = "validation_error"
    NOT_FOUND = "not_found"
    PERMISSION_DENIED = "permission_denied"
    GOVERNANCE_BLOCKED = "governance_blocked"
    APPROVAL_REQUIRED = "approval_required"
    BUDGET_EXCEEDED = "budget_exceeded"
    TOOL_UNAVAILABLE = "tool_unavailable"
    PROVIDER_ERROR = "provider_error"
    TRANSIENT_ERROR = "transient_error"


@dataclass
class GeoLinkError(Exception):
    code: ErrorCode
    message: str
    retryable: bool = False
    details: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        return f"[{self.code.value}] {self.message}"


@dataclass(frozen=True)
class RoutingWeights:
    quality: float = 0.45
    reliability: float = 0.30
    cost: float = 0.15
    latency: float = 0.10


@dataclass(frozen=True)
class CandidateMetrics:
    candidate_id: str
    quality_score: float
    reliability_score: float
    cost_usd: float = 0.0
    latency_ms: float = 10.0


def score_candidate(
    metrics: CandidateMetrics,
    weights: RoutingWeights,
    max_cost_usd: float = 0.05,
    max_latency_ms: float = 5000.0,
) -> float:
    q = max(0.0, min(1.0, metrics.quality_score))
    r = max(0.0, min(1.0, metrics.reliability_score))
    c_norm = 1.0 - max(0.0, min(1.0, metrics.cost_usd / max(max_cost_usd, 1e-9)))
    l_norm = 1.0 - max(0.0, min(1.0, metrics.latency_ms / max(max_latency_ms, 1.0)))

    total_w = max(1e-9, weights.quality + weights.reliability + weights.cost + weights.latency)
    raw = (
        weights.quality * q
        + weights.reliability * r
        + weights.cost * c_norm
        + weights.latency * l_norm
    ) / total_w
    return round(raw, 4)


def rank_candidates(
    candidates: list[CandidateMetrics],
    weights: RoutingWeights,
) -> list[tuple[CandidateMetrics, float]]:
    scored = [(c, score_candidate(c, weights)) for c in candidates]
    scored.sort(key=lambda pair: pair[1], reverse=True)
    return scored


def update_reliability(current: float, success: bool, alpha: float = 0.25) -> float:
    a = max(0.01, min(0.99, alpha))
    target = 1.0 if success else 0.0
    updated = (1.0 - a) * max(0.0, min(1.0, current)) + a * target
    return round(max(0.0, min(1.0, updated)), 4)


def retry_delay(attempt: int, base_sec: float = 0.1, max_sec: float = 2.0, jitter_ratio: float = 0.2) -> float:
    exp_val = min(max_sec, base_sec * (2.0 ** max(0, attempt)))
    jitter = exp_val * jitter_ratio * random.uniform(-1.0, 1.0)
    return max(0.01, round(exp_val + jitter, 4))


@dataclass
class SystemConfig:
    mode: ExecutionMode = field(
        default_factory=lambda: ExecutionMode.LIVE
        if os.getenv("GEOLINK_MODE", "mock").strip().lower() == "live"
        else ExecutionMode.MOCK
    )
    budget_cap_usd: float | None = field(
        default_factory=lambda: float(os.getenv("GEOLINK_BUDGET_CAP_USD", "0.0"))
    )
    reliability_alpha: float = 0.25
    routing_weights: RoutingWeights = field(default_factory=RoutingWeights)


@dataclass
class AgentDefinition:
    agent_id: str
    role: str
    allowed_tools: tuple[str, ...]
    preferred_models: tuple[str, ...]
    permissions: tuple[str, ...]
    memory_namespaces: tuple[str, ...] = ("working", "projects", "knowledge")
    evaluation_criteria: dict[str, float] = field(
        default_factory=lambda: {"correctness": 0.5, "policy_compliance": 0.3, "efficiency": 0.2}
    )
    active: bool = True


@dataclass
class TaskRecord:
    task_id: str
    project_id: str
    title: str
    description: str = ""
    status: TaskStatus = TaskStatus.PENDING
    assigned_agent: str | None = None
    result_summary: str = ""


@dataclass
class DecisionRecord:
    topic: str
    chosen_option: str
    rationale: str
    requires_human_approval: bool = False
    approved: bool = True
    record_id: str = field(default_factory=lambda: new_id("dec"))
    timestamp: float = field(default_factory=utc_now_ts)


@dataclass
class KnowledgeEntry:
    domain: str
    title: str
    content: str
    tags: tuple[str, ...] = ()
    entry_id: str = field(default_factory=lambda: new_id("knw"))
    timestamp: float = field(default_factory=utc_now_ts)


@dataclass
class ExecutionRecord:
    target: str
    status: str
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)
    exec_id: str = field(default_factory=lambda: new_id("exec"))
    timestamp: float = field(default_factory=utc_now_ts)


@dataclass
class EvolutionProposal:
    target_component: str
    summary: str
    diff_or_plan: str
    proposed_by: str
    experimental_branch: str
    proposal_id: str = field(default_factory=lambda: new_id("evo"))
    status: str = "proposed"
    verification_passed: bool = False
    approved: bool = False
    created_at: float = field(default_factory=utc_now_ts)


@dataclass
class ModelRequest:
    task_type: str
    prompt: str
    preferred_providers: tuple[str, ...] = ()
    allow_fallback: bool = True
    estimated_cost_usd: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)
    request_id: str = field(default_factory=lambda: new_id("req"))


@dataclass
class ModelResponse:
    request_id: str
    provider: str
    model: str
    content: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    is_mock: bool = True


class SegmentedMemoryStore:
    """Isolated memory store across working, projects, decisions, executions, and knowledge."""

    def __init__(self) -> None:
        self.working: dict[str, Any] = {}
        self.projects: dict[str, dict[str, Any]] = {}
        self.tasks: dict[str, dict[str, TaskRecord]] = {}
        self.decisions: list[DecisionRecord] = []
        self.executions: list[ExecutionRecord] = []
        self.knowledge: list[KnowledgeEntry] = []

    def create_project(self, name: str, objective: str) -> str:
        project_id = new_id("proj")
        self.projects[project_id] = {
            "project_id": project_id,
            "name": name,
            "objective": objective,
            "created_at": utc_now_ts(),
        }
        self.tasks.setdefault(project_id, {})
        return project_id

    def add_task(self, project_id: str, task: TaskRecord) -> None:
        if project_id not in self.projects:
            raise GeoLinkError(ErrorCode.NOT_FOUND, f"Project '{project_id}' not found")
        self.tasks.setdefault(project_id, {})[task.task_id] = task

    def update_task_status(
        self,
        project_id: str,
        task_id: str,
        status: TaskStatus,
        result_summary: str | None = None,
    ) -> TaskRecord:
        if project_id not in self.tasks or task_id not in self.tasks[project_id]:
            raise GeoLinkError(ErrorCode.NOT_FOUND, f"Task '{task_id}' not found in '{project_id}'")
        task = self.tasks[project_id][task_id]
        task.status = status
        if result_summary is not None:
            task.result_summary = result_summary
        return task

    def record_decision(self, record: DecisionRecord) -> None:
        self.decisions.append(record)

    def record_execution(
        self,
        target: str,
        status: str,
        cost_usd: float = 0.0,
        latency_ms: float = 0.0,
        metadata: dict[str, Any] | None = None,
    ) -> ExecutionRecord:
        rec = ExecutionRecord(
            target=target,
            status=status,
            cost_usd=cost_usd,
            latency_ms=latency_ms,
            metadata=dict(metadata or {}),
        )
        self.executions.append(rec)
        return rec

    def add_knowledge(self, entry: KnowledgeEntry) -> None:
        self.knowledge.append(entry)

    def search_knowledge(self, query: str) -> list[KnowledgeEntry]:
        q = query.strip().lower()
        if not q:
            return list(self.knowledge)
        return [
            k
            for k in self.knowledge
            if q in k.title.lower() or q in k.content.lower() or any(q in t.lower() for t in k.tags)
        ]

    def total_spent_usd(self) -> float:
        return round(sum(max(0.0, e.cost_usd) for e in self.executions), 8)


def redact_secrets(value: Any) -> Any:
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            if any(token in str(k).lower() for token in ("key", "secret", "token", "password", "auth")):
                sanitized[k] = "***REDACTED***"
            else:
                sanitized[k] = redact_secrets(v)
        return sanitized
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    return value


ToolHandlerFn = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass
class ToolSpec:
    name: str
    description: str
    handler: ToolHandlerFn
    required_permissions: tuple[str, ...] = ()
    is_mock: bool = False


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec:
        if name not in self._tools:
            raise GeoLinkError(ErrorCode.NOT_FOUND, f"Tool '{name}' is not registered")
        return self._tools[name]

    def list_tools(self) -> list[str]:
        return list(self._tools.keys())


class ToolRouter:
    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry

    def resolve(self, tool_name: str, agent_permissions: tuple[str, ...] = ()) -> ToolSpec:
        spec = self.registry.get(tool_name)
        granted = set(agent_permissions)
        missing = [p for p in spec.required_permissions if p not in granted]
        if missing:
            raise GeoLinkError(
                ErrorCode.PERMISSION_DENIED,
                f"Missing permissions for tool '{tool_name}': {missing}",
            )
        return spec


class MockToolRunner:
    def run(self, tool_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "tool": tool_name,
            "status": "mock_ok",
            "echo": redact_secrets(payload),
        }


class ToolExecutionEngine:
    def __init__(
        self,
        registry: ToolRegistry,
        router: ToolRouter,
        config: SystemConfig | None = None,
        memory: SegmentedMemoryStore | None = None,
        mock_runner: MockToolRunner | None = None,
    ) -> None:
        self.registry = registry
        self.router = router
        self.config = config or SystemConfig()
        self.memory = memory
        self.mock_runner = mock_runner or MockToolRunner()
        self._idempotency_cache: dict[str, dict[str, Any]] = {}

    def execute(
        self,
        tool_name: str,
        payload: dict[str, Any],
        agent_permissions: tuple[str, ...] = (),
        idempotency_key: str | None = None,
        mode: ExecutionMode | None = None,
    ) -> dict[str, Any]:
        if idempotency_key and idempotency_key in self._idempotency_cache:
            return dict(self._idempotency_cache[idempotency_key])

        spec = self.router.resolve(tool_name, agent_permissions=agent_permissions)
        effective_mode = mode or self.config.mode
        start = time.perf_counter()

        if effective_mode == ExecutionMode.MOCK or spec.is_mock:
            result = self.mock_runner.run(tool_name, payload)
        else:
            result = spec.handler(payload)

        latency_ms = round((time.perf_counter() - start) * 1000.0 + 0.2, 3)
        if self.memory is not None:
            self.memory.record_execution(
                target=f"tool:{tool_name}",
                status="ok",
                cost_usd=0.0,
                latency_ms=latency_ms,
                metadata={"payload": redact_secrets(payload)},
            )

        if idempotency_key:
            self._idempotency_cache[idempotency_key] = dict(result)
        return result


class ModelProviderAdapter(ABC):
    provider_name: str = "base"

    @abstractmethod
    def invoke(self, request: ModelRequest) -> ModelResponse:
        raise NotImplementedError


@dataclass
class MockModelAdapter(ModelProviderAdapter):
    provider_name: str = "mock"
    default_model: str = "mock-model-v1"
    cost_per_1k_tokens_usd: float = 0.0

    def invoke(self, request: ModelRequest) -> ModelResponse:
        start = time.perf_counter()
        model_name = str(request.metadata.get("model") or self.default_model)
        in_tokens = max(1, len(request.prompt.split()))
        out_tokens = max(3, in_tokens * 2)
        cost = round(((in_tokens + out_tokens) / 1000.0) * max(0.0, self.cost_per_1k_tokens_usd), 8)
        latency_ms = round((time.perf_counter() - start) * 1000.0 + 0.5, 3)
        return ModelResponse(
            request_id=request.request_id,
            provider=self.provider_name,
            model=model_name,
            content=f"[MOCK:{self.provider_name}/{model_name}] ({request.task_type}): {request.prompt}",
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            cost_usd=cost,
            latency_ms=latency_ms,
            is_mock=True,
        )


@dataclass(frozen=True)
class ModelPricing:
    input_per_1m_usd: float = 0.0
    output_per_1m_usd: float = 0.0

    def estimate_cost(self, input_tokens: int, output_tokens: int) -> float:
        in_cost = (max(0, input_tokens) / 1_000_000.0) * max(0.0, self.input_per_1m_usd)
        out_cost = (max(0, output_tokens) / 1_000_000.0) * max(0.0, self.output_per_1m_usd)
        return round(in_cost + out_cost, 8)


def _post_json(url: str, headers: dict[str, str], payload: dict[str, Any], timeout_sec: float) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url=url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        retryable = exc.code in (429, 500, 502, 503, 504)
        raise GeoLinkError(
            code=ErrorCode.TRANSIENT_ERROR if retryable else ErrorCode.PROVIDER_ERROR,
            message=f"HTTP {exc.code}: {exc.reason}",
            retryable=retryable,
        ) from exc
    except urllib.error.URLError as exc:
        raise GeoLinkError(
            code=ErrorCode.TRANSIENT_ERROR,
            message=f"Network error: {exc.reason}",
            retryable=True,
        ) from exc


@dataclass
class GeminiProviderAdapter(ModelProviderAdapter):
    provider_name: str = "gemini"
    api_key: str | None = None
    default_model: str = "gemini-2.5-flash"
    pricing: ModelPricing = field(default_factory=ModelPricing)
    mode: ExecutionMode = ExecutionMode.MOCK
    timeout_sec: float = 20.0

    def invoke(self, request: ModelRequest) -> ModelResponse:
        model_name = str(request.metadata.get("model") or self.default_model)
        if self.mode == ExecutionMode.MOCK or not self.api_key:
            return MockModelAdapter(provider_name=self.provider_name, default_model=model_name).invoke(request)

        start = time.perf_counter()
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{urllib.parse.quote(model_name)}:generateContent?key={urllib.parse.quote(self.api_key)}"
        )
        data = _post_json(
            url=url,
            headers={"Content-Type": "application/json"},
            payload={"contents": [{"parts": [{"text": request.prompt}]}]},
            timeout_sec=self.timeout_sec,
        )
        candidates = data.get("candidates") or []
        parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
        text = "".join(str(p.get("text") or "") for p in parts)
        usage = data.get("usageMetadata") or {}
        in_tok = int(usage.get("promptTokenCount") or max(1, len(request.prompt.split())))
        out_tok = int(usage.get("candidatesTokenCount") or max(1, len(text.split())))
        cost = self.pricing.estimate_cost(in_tok, out_tok)
        return ModelResponse(
            request_id=request.request_id,
            provider=self.provider_name,
            model=model_name,
            content=text,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=cost,
            latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            is_mock=False,
        )


@dataclass
class OpenAIProviderAdapter(ModelProviderAdapter):
    provider_name: str = "openai"
    api_key: str | None = None
    default_model: str = "gpt-4o-mini"
    pricing: ModelPricing = field(default_factory=ModelPricing)
    mode: ExecutionMode = ExecutionMode.MOCK
    timeout_sec: float = 20.0

    def invoke(self, request: ModelRequest) -> ModelResponse:
        model_name = str(request.metadata.get("model") or self.default_model)
        if self.mode == ExecutionMode.MOCK or not self.api_key:
            return MockModelAdapter(provider_name=self.provider_name, default_model=model_name).invoke(request)

        start = time.perf_counter()
        data = _post_json(
            url="https://api.openai.com/v1/chat/completions",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            payload={
                "model": model_name,
                "messages": [{"role": "user", "content": request.prompt}],
            },
            timeout_sec=self.timeout_sec,
        )
        choices = data.get("choices") or []
        msg = (choices[0].get("message") or {}) if choices else {}
        text = str(msg.get("content") or "")
        usage = data.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens") or max(1, len(request.prompt.split())))
        out_tok = int(usage.get("completion_tokens") or max(1, len(text.split())))
        cost = self.pricing.estimate_cost(in_tok, out_tok)
        return ModelResponse(
            request_id=request.request_id,
            provider=self.provider_name,
            model=model_name,
            content=text,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=cost,
            latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            is_mock=False,
        )


@dataclass
class DeepSeekProviderAdapter(ModelProviderAdapter):
    provider_name: str = "deepseek"
    api_key: str | None = None
    default_model: str = "deepseek-chat"
    pricing: ModelPricing = field(default_factory=ModelPricing)
    mode: ExecutionMode = ExecutionMode.MOCK
    timeout_sec: float = 20.0

    def invoke(self, request: ModelRequest) -> ModelResponse:
        model_name = str(request.metadata.get("model") or self.default_model)
        if self.mode == ExecutionMode.MOCK or not self.api_key:
            return MockModelAdapter(provider_name=self.provider_name, default_model=model_name).invoke(request)

        start = time.perf_counter()
        data = _post_json(
            url="https://api.deepseek.com/chat/completions",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            payload={
                "model": model_name,
                "messages": [{"role": "user", "content": request.prompt}],
            },
            timeout_sec=self.timeout_sec,
        )
        choices = data.get("choices") or []
        msg = (choices[0].get("message") or {}) if choices else {}
        text = str(msg.get("content") or "")
        usage = data.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens") or max(1, len(request.prompt.split())))
        out_tok = int(usage.get("completion_tokens") or max(1, len(text.split())))
        cost = self.pricing.estimate_cost(in_tok, out_tok)
        return ModelResponse(
            request_id=request.request_id,
            provider=self.provider_name,
            model=model_name,
            content=text,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=cost,
            latency_ms=round((time.perf_counter() - start) * 1000.0, 3),
            is_mock=False,
        )


@dataclass
class ProviderStats:
    provider: str
    calls: int = 0
    successes: int = 0
    failures: int = 0
    total_cost_usd: float = 0.0
    reliability_score: float = 0.90
    avg_latency_ms: float = 0.0


class ModelGateway:
    def __init__(
        self,
        config: SystemConfig | None = None,
        memory: SegmentedMemoryStore | None = None,
    ) -> None:
        self.config = config or SystemConfig()
        self.memory = memory
        self._adapters: dict[str, ModelProviderAdapter] = {}
        self._stats: dict[str, ProviderStats] = {}

    def register_adapter(self, adapter: ModelProviderAdapter) -> None:
        name = adapter.provider_name.strip().lower()
        if not name:
            raise GeoLinkError(ErrorCode.VALIDATION_ERROR, "Adapter provider_name cannot be empty")
        self._adapters[name] = adapter
        if name not in self._stats:
            self._stats[name] = ProviderStats(provider=name)

    def get_stats(self) -> dict[str, ProviderStats]:
        return dict(self._stats)

    def _ordered_providers(self, request: ModelRequest) -> list[str]:
        preferred = [p.strip().lower() for p in request.preferred_providers if p.strip()]
        registered = list(self._adapters.keys())
        if preferred:
            ordered = [p for p in preferred if p in self._adapters]
            if request.allow_fallback:
                for p in registered:
                    if p not in ordered:
                        ordered.append(p)
        else:
            ordered = registered
        ordered.sort(
            key=lambda p: self._stats.get(p, ProviderStats(provider=p)).reliability_score,
            reverse=True,
        )
        return ordered

    def _check_budget(self, request: ModelRequest, effective_mode: ExecutionMode) -> None:
        if effective_mode == ExecutionMode.MOCK or self.config.budget_cap_usd is None:
            return
        spent = self.memory.total_spent_usd() if self.memory is not None else 0.0
        projected = spent + max(0.0, float(request.estimated_cost_usd))
        if projected > self.config.budget_cap_usd + 1e-12:
            raise GeoLinkError(
                ErrorCode.BUDGET_EXCEEDED,
                f"Budget exceeded: projected={projected:.6f} USD > cap={self.config.budget_cap_usd:.6f} USD",
                retryable=False,
            )

    def generate(
        self,
        request: ModelRequest,
        mode: ExecutionMode | None = None,
        max_retries_per_provider: int = 2,
    ) -> ModelResponse:
        effective_mode = mode or self.config.mode
        self._check_budget(request, effective_mode)
        candidates = self._ordered_providers(request)
        if not candidates:
            raise GeoLinkError(ErrorCode.TOOL_UNAVAILABLE, "No registered model provider adapter available")

        last_error: GeoLinkError | None = None
        for provider_name in candidates:
            adapter = self._adapters[provider_name]
            stats = self._stats.setdefault(provider_name, ProviderStats(provider=provider_name))
            for attempt in range(max_retries_per_provider + 1):
                stats.calls += 1
                try:
                    if hasattr(adapter, "mode"):
                        setattr(adapter, "mode", effective_mode)
                    response = adapter.invoke(request)
                    if effective_mode == ExecutionMode.LIVE and self.config.budget_cap_usd is not None:
                        spent_before = self.memory.total_spent_usd() if self.memory is not None else 0.0
                        if spent_before + response.cost_usd > self.config.budget_cap_usd + 1e-12:
                            raise GeoLinkError(
                                ErrorCode.BUDGET_EXCEEDED,
                                f"Response cost {response.cost_usd} exceeds budget cap {self.config.budget_cap_usd}",
                                retryable=False,
                            )
                    stats.successes += 1
                    stats.total_cost_usd = round(stats.total_cost_usd + response.cost_usd, 8)
                    prev_calls = max(1, stats.successes)
                    stats.avg_latency_ms = round(
                        ((stats.avg_latency_ms * (prev_calls - 1)) + response.latency_ms) / prev_calls,
                        3,
                    )
                    stats.reliability_score = update_reliability(
                        current=stats.reliability_score,
                        success=True,
                        alpha=self.config.reliability_alpha,
                    )
                    if self.memory is not None:
                        self.memory.record_execution(
                            target=f"model:{provider_name}/{response.model}",
                            status="mock_ok" if response.is_mock else "ok",
                            cost_usd=response.cost_usd,
                            latency_ms=response.latency_ms,
                            metadata={"request_id": request.request_id, "task_type": request.task_type},
                        )
                    return response
                except GeoLinkError as exc:
                    last_error = exc
                    stats.failures += 1
                    stats.reliability_score = update_reliability(
                        current=stats.reliability_score,
                        success=False,
                        alpha=self.config.reliability_alpha,
                    )
                    if exc.code == ErrorCode.BUDGET_EXCEEDED or not exc.retryable or attempt >= max_retries_per_provider:
                        break
                    time.sleep(min(retry_delay(attempt=attempt), 0.25))
            if not request.allow_fallback:
                break

        raise last_error or GeoLinkError(ErrorCode.PROVIDER_ERROR, "All candidate model providers failed")


@dataclass
class GitHubRepositoryConnector:
    repo: str
    token: str | None = None
    default_branch: str = "main"
    mode: ExecutionMode = ExecutionMode.MOCK
    api_base: str = "https://api.github.com"
    timeout_sec: float = 20.0
    _mock_files: dict[tuple[str, str], str] = field(default_factory=dict)

    def read_file(self, path: str, ref: str | None = None) -> str:
        branch = ref or self.default_branch
        if self.mode == ExecutionMode.MOCK:
            key = (branch, path)
            if key not in self._mock_files:
                raise GeoLinkError(ErrorCode.NOT_FOUND, f"Mock file not found: {path}@{branch}")
            return self._mock_files[key]
        if not self.token:
            raise GeoLinkError(ErrorCode.PERMISSION_DENIED, "GITHUB_TOKEN is required for LIVE GitHub operations")
        query = urllib.parse.urlencode({"ref": branch})
        url = f"{self.api_base.rstrip('/')}/repos/{self.repo}/contents/{path}?{query}"
        req = urllib.request.Request(
            url=url,
            headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {self.token}"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        content_b64 = str(res.get("content") or "").replace("\n", "")
        return base64.b64decode(content_b64).decode("utf-8")

    def upsert_file(self, path: str, content: str, message: str, branch: str | None = None) -> dict[str, Any]:
        target_branch = branch or self.default_branch
        if self.mode == ExecutionMode.MOCK:
            self._mock_files[(target_branch, path)] = content
            return {
                "commit_id": new_id("mocksha")[:12],
                "path": path,
                "branch": target_branch,
                "message": message,
                "is_mock": True,
            }
        if not self.token:
            raise GeoLinkError(ErrorCode.PERMISSION_DENIED, "GITHUB_TOKEN is required for LIVE GitHub operations")
        encoded = base64.b64encode(content.encode("utf-8")).decode("ascii")
        url = f"{self.api_base.rstrip('/')}/repos/{self.repo}/contents/{path}"
        body = json.dumps({"message": message, "content": encoded, "branch": target_branch}).encode("utf-8")
        req = urllib.request.Request(
            url=url,
            data=body,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
            method="PUT",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8"))
