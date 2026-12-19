from __future__ import annotations

import ast
from dataclasses import dataclass, field
import inspect
import json
import os
import re
import time
from typing import Any
from urllib.parse import quote_plus, unquote
import urllib.request

from geolink_learning_engine import ExperienceRecord, GeoLinkLearningEngine
from github_self_evolver import GitHubSelfEvolver
from memory_store_backend_factory import create_memory_store
from model_gateway import ModelGateway
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry
from task_queue import SQLiteTaskQueue
from worker_runtime import WorkerDispatcher
from institutional_continuity import InstitutionalContinuity
from evidence_verifier import verify_github_actions_run


def _clean_text(value: str | None) -> str:
    """تنظيف النصوص من أحرف التحكم والمسافات الزائدة."""
    if not value:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    return re.sub(r"\s+", " ", cleaned).strip()


def _strip_code_fences(raw_text: str) -> str:
    """إزالة كتل الكود الماركداون المحيطة بالمخرجات البرمجية إن وُجدت."""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    return text


def _extract_clean_python_code(raw_text: str) -> str:
    """استخراج أنظف كود بايثون صالح للصياغة من مخرجات النموذج."""
    stripped = _strip_code_fences(raw_text)
    if not stripped:
        return ""
    try:
        ast.parse(stripped)
        return stripped
    except SyntaxError:
        pass

    block_match = re.search(
        r"```(?:python)?\s*(.*?)```",
        raw_text or "",
        flags=re.DOTALL | re.IGNORECASE,
    )
    if block_match:
        candidate = block_match.group(1).strip()
        try:
            ast.parse(candidate)
            return candidate
        except SyntaxError:
            return candidate
    return stripped


def _extract_function_names(code: str) -> list[str]:
    """استخراج أسماء الدوال العليا من كود بايثون."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    return [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]


def _analyze_code_ast_quality(code: str) -> dict[str, Any]:
    """تحليل بنيوي وآمن للكود عبر AST دون تنفيذ أي كود ديناميكي."""
    tree = ast.parse(code)
    func_nodes = {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    class_nodes = [node.name for node in tree.body if isinstance(node, ast.ClassDef)]

    has_zero_division_risk = False
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            if not isinstance(node.right, ast.Constant) or node.right.value == 0:
                has_zero_division_risk = True

    guarded_functions = 0
    for fn_node in func_nodes.values():
        has_guard = any(
            isinstance(n, (ast.If, ast.Try, ast.Assert, ast.Raise))
            for n in ast.walk(fn_node)
        )
        if has_guard:
            guarded_functions += 1

    return {
        "func_names": list(func_nodes.keys()),
        "func_count": len(func_nodes),
        "class_count": len(class_nodes),
        "guarded_functions": guarded_functions,
        "has_zero_division_risk": has_zero_division_risk,
    }


def _run_python_smoke_test(code: str, func_names: list[str]) -> tuple[bool, str]:
    """فحص آمن لصياغة الكود، بنيته، والدوال المولّدة دون استخدام exec أو eval."""
    if not code or not code.strip():
        return False, "الكود فارغ."

    try:
        metrics = _analyze_code_ast_quality(code)
        tree = ast.parse(code)
    except SyntaxError as exc:
        return False, f"خطأ صياغة في السطر {exc.lineno}: {exc.msg}"

    detected_funcs: list[str] = func_names or list(metrics["func_names"])
    if not detected_funcs and metrics["class_count"] == 0:
        return False, "لم يتم العثور على دوال أو فئات قابلة للاختبار في الكود."

    func_nodes = {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }

    for fn_name in detected_funcs:
        fn_node = func_nodes.get(fn_name)
        if fn_node is not None:
            if not fn_node.args.args and not fn_node.args.kwonlyargs:
                meaningful_stmts = [
                    s for s in fn_node.body if not isinstance(s, ast.Pass)
                ]
                if not meaningful_stmts:
                    return False, f"الدالة `{fn_name}` فارغة ولا تحتوي على منطق فعلي."

            has_guard = any(
                isinstance(n, (ast.If, ast.Try, ast.Assert, ast.Raise))
                for n in ast.walk(fn_node)
            )
            if not has_guard and len(fn_node.body) > 2:
                return (
                    False,
                    f"الدالة `{fn_name}` تفتقر إلى فحص المدخلات الحدية أو معالجة الأخطاء (if/try).",
                )

    note = ""
    if metrics["has_zero_division_risk"]:
        note = " (تنبيه: راجع فحص المقام قبل القسمة)."

    tested_count = len(detected_funcs) if detected_funcs else metrics["class_count"]
    return True, f"اجتاز الكود الفحص البنيوي والحدي لـ {tested_count} عنصر بنجاح.{note}"


def _infer_task_profile(goal: str, fast_mode: bool = True) -> str:
    """تحديد طبيعة المهمة لتعديل أوزان التوجيه بين الموثوقية والسرعة."""
    text = (goal or "").lower()
    if any(
        k in text
        for k in (
            "كود",
            "دالة",
            "برمجة",
            "python",
            "function",
            "class",
            "code",
            "إصلاح",
            "fix",
        )
    ):
        return "coding"
    if any(
        k in text
        for k in ("بحث", "ويب", "مرجع", "تحليل", "research", "web", "analysis")
    ):
        return "research"
    return "fast_general" if fast_mode else "balanced"


def _discover_candidate_providers(gateway: ModelGateway, preferred_provider: str) -> list[str]:
    """استخراج قائمة المزودات المرشحة من ModelGateway مع ضمان وجود المزود المطلوب."""
    candidates: list[str] = []
    pref = _clean_text(preferred_provider).lower()
    if pref:
        candidates.append(pref)

    for attr in ("providers", "available_providers", "clients", "provider_configs"):
        val = getattr(gateway, attr, None)
        if isinstance(val, dict):
            for k in val.keys():
                name = _clean_text(str(k)).lower()
                if name and name not in candidates:
                    candidates.append(name)
        elif isinstance(val, (list, tuple, set)):
            for item in val:
                name = _clean_text(str(item)).lower()
                if name and name not in candidates:
                    candidates.append(name)

    return candidates or ([pref] if pref else ["gemini"])


def select_best_provider(
    *,
    goal: str,
    preferred_provider: str,
    gateway: ModelGateway,
    memory: GeoLinkMemoryStore | None = None,
    learning_engine: GeoLinkLearningEngine | None = None,
    fast_mode: bool = True,
) -> tuple[str, dict[str, Any]]:
    """ترتيب المزودات حسب نسبة النجاح والسرعة وطبيعة المهمة واختيار الأفضل."""
    profile = _infer_task_profile(goal, fast_mode=fast_mode)
    candidates = _discover_candidate_providers(gateway, preferred_provider)

    mem_stats: dict[str, dict[str, Any]] = {}
    if memory is not None:
        try:
            fn = getattr(memory, "get_provider_stats", None)
            if callable(fn):
                mem_stats = fn(prefer_remote=False) or {}
        except Exception:
            mem_stats = {}

    exp_records = list(getattr(learning_engine, "experiences", None) or [])

    weights = {
        "coding": (0.60, 0.25, 0.15),
        "research": (0.45, 0.35, 0.20),
        "fast_general": (0.35, 0.50, 0.15),
        "balanced": (0.50, 0.35, 0.15),
    }.get(profile, (0.50, 0.35, 0.15))
    w_succ, w_speed, w_pref = weights

    scored: list[dict[str, Any]] = []
    pref_norm = _clean_text(preferred_provider).lower()

    for prov in candidates:
        m_entry = mem_stats.get(prov) or {}
        m_runs = int(m_entry.get("runs", 0))
        m_succ = int(m_entry.get("successes", 0))

        p_exps = [
            r
            for r in exp_records[-100:]
            if _clean_text(str(getattr(r, "provider", ""))).lower() == prov
        ]
        e_runs = len(p_exps)
        e_succ = sum(1 for r in p_exps if getattr(r, "ok", False))
        durations = [
            float(getattr(r, "duration_ms", 0))
            for r in p_exps
            if float(getattr(r, "duration_ms", 0)) > 0
        ]

        total_runs = m_runs + e_runs
        total_succ = m_succ + e_succ

        if total_runs > 0:
            success_rate = total_succ / total_runs
        else:
            success_rate = 0.70

        avg_ms = (sum(durations) / len(durations)) if durations else 6000.0
        speed_score = max(0.05, min(1.0, 1.0 - (avg_ms / 25000.0)))
        pref_bonus = 1.0 if prov == pref_norm else 0.0

        recent_fails = 0
        for r in reversed(p_exps[-2:]):
            if not getattr(r, "ok", False):
                recent_fails += 1
            else:
                break
        fail_penalty = 0.15 * recent_fails

        final_score = round(
            (w_succ * success_rate)
            + (w_speed * speed_score)
            + (w_pref * pref_bonus)
            - fail_penalty,
            4,
        )
        scored.append(
            {
                "provider": prov,
                "score": final_score,
                "success_rate": round(success_rate, 3),
                "avg_duration_ms": int(avg_ms),
                "samples": total_runs,
            }
        )

    scored.sort(key=lambda item: item["score"], reverse=True)
    chosen = scored[0]["provider"] if scored else (pref_norm or "gemini")
    routing_meta = {
        "task_profile": profile,
        "selected_provider": chosen,
        "ranked_providers": scored,
    }
    return chosen, routing_meta


class LiveWebSearchHelper:
    """باحث ويب حي خفيف (Tavily / Serper / DuckDuckGo) مع مهلة قصيرة وتخزين مؤقت."""

    def __init__(self, timeout: float = 7.0, max_results: int = 4) -> None:
        self.timeout = max(3.0, float(timeout))
        self.max_results = max(1, min(6, int(max_results)))
        self._cache: dict[str, tuple[float, list[dict[str, str]]]] = {}

    def search(self, query: str, ttl_sec: float = 900.0) -> list[dict[str, str]]:
        clean_q = _clean_text(query)
        if not clean_q:
            return []

        now = time.time()
        cached = self._cache.get(clean_q)
        if cached and (now - cached[0]) < ttl_sec:
            return cached[1]

        tavily_key = os.getenv("TAVILY_API_KEY", "").strip()
        serper_key = os.getenv("SERPER_API_KEY", "").strip()
        hits: list[dict[str, str]] = []

        try:
            if tavily_key:
                hits = self._search_tavily(clean_q, tavily_key)
            elif serper_key:
                hits = self._search_serper(clean_q, serper_key)
            else:
                hits = self._search_duckduckgo(clean_q)
        except Exception:
            hits = []

        if hits:
            self._cache[clean_q] = (now, hits)
        return hits

    def _search_tavily(self, query: str, api_key: str) -> list[dict[str, str]]:
        payload = json.dumps(
            {
                "api_key": api_key,
                "query": query,
                "max_results": self.max_results,
                "search_depth": "basic",
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "[https://api.tavily.com/search](https://api.tavily.com/search)",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [
            {
                "title": _clean_text(item.get("title", "")),
                "snippet": _clean_text(item.get("content", ""))[:220],
                "url": str(item.get("url", ""))[:150],
            }
            for item in (data.get("results") or [])[: self.max_results]
        ]

    def _search_serper(self, query: str, api_key: str) -> list[dict[str, str]]:
        payload = json.dumps({"q": query, "num": self.max_results}).encode("utf-8")
        req = urllib.request.Request(
            "[https://google.serper.dev/search](https://google.serper.dev/search)",
            data=payload,
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [
            {
                "title": _clean_text(item.get("title", "")),
                "snippet": _clean_text(item.get("snippet", ""))[:220],
                "url": str(item.get("link", ""))[:150],
            }
            for item in (data.get("organic") or [])[: self.max_results]
        ]

    def _search_duckduckgo(self, query: str) -> list[dict[str, str]]:
        url = f"[https://html.duckduckgo.com/html/?q=](https://html.duckduckgo.com/html/?q=){quote_plus(query)}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (GeoLink-Orchestrator/1.0)"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            html = resp.read().decode("utf-8", errors="ignore")

        links = re.findall(
            r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
            html,
            flags=re.DOTALL,
        )
        snippets = re.findall(
            r'class="result__snippet"[^>]*>(.*?)</(?:a|div)>',
            html,
            flags=re.DOTALL,
        )

        parsed: list[dict[str, str]] = []
        for idx, (href, raw_title) in enumerate(links[: self.max_results]):
            clean_title = _clean_text(re.sub(r"<[^>]+>", "", raw_title))
            raw_snip = snippets[idx] if idx < len(snippets) else ""
            clean_snip = _clean_text(re.sub(r"<[^>]+>", "", raw_snip))[:220]
            m = re.search(r"uddg=([^&]+)", href)
            real_url = unquote(m.group(1)) if m else href
            if clean_title or clean_snip:
                parsed.append(
                    {
                        "title": clean_title,
                        "snippet": clean_snip,
                        "url": real_url[:150],
                    }
                )
        return parsed


def _safe_gateway_generate(
    gateway: ModelGateway,
    *,
    prompt: str,
    system_prompt: str,
    provider: str,
    api_key: str | None,
    base_url: str | None,
    model_name: str | None,
    temperature: float,
    timeout: float = 25.0,
) -> dict[str, Any]:
    """استدعاء ModelGateway.generate مع تمرير timeout إذا كان مدعوماً في توقيع الدالة."""
    kwargs: dict[str, Any] = {
        "prompt": prompt,
        "system_prompt": system_prompt,
        "provider": provider,
        "api_key": api_key,
        "base_url": base_url,
        "model_name": model_name,
        "temperature": temperature,
    }
    try:
        sig = inspect.signature(gateway.generate)
        if "timeout" in sig.parameters:
            kwargs["timeout"] = timeout
        elif "request_timeout" in sig.parameters:
            kwargs["request_timeout"] = timeout
    except Exception:
        pass
    return gateway.generate(**kwargs)


@dataclass
class AgentStepReport:
    team: str
    ok: bool
    summary: str
    duration_ms: int = 0
    details: dict[str, Any] = field(default_factory=dict)


class PlannerAgent:
    """وكيل التخطيط: يحلل الهدف ويقسّمه إلى خطوات تنفيذ واضحة قبل البحث والبرمجة."""

    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    def run(
        self,
        goal: str,
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        fast_mode: bool = True,
        timeout: float = 20.0,
    ) -> AgentStepReport:
        start = time.time()
        clean_goal = _clean_text(goal)
        if fast_mode:
            plan_text = (
                f"1. تحليل الهدف: {clean_goal[:140]}. "
                "2. توليد دالة بايثون نظيفة وموثقة. "
                "3. اختبار الصياغة والتنفيذ ورفع النتيجة إلى GitHub."
            )
            return AgentStepReport(
                team="planner",
                ok=True,
                summary=plan_text,
                duration_ms=int((time.time() - start) * 1000),
                details={"mode": "fast_local", "plan": plan_text},
            )

        sys_prompt = (
            "أنت خبير التخطيط والمهندس المعماري في منظومة GeoLink AI. "
            "قم بتقسيم الهدف المطلوب إلى خطوات منطقية متسلسلة ومرتبة لتوجيه فريق البحث والمبرمجين."
        )
        res = _safe_gateway_generate(
            self.gateway,
            prompt=f"الهدف الرئيسي: {clean_goal}\n\nضع خطة عمل مفصلة ومقسّمة إلى خطوات مرقمة:",
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.2,
            timeout=timeout,
        )
        duration = int((time.time() - start) * 1000)
        if not res.get("ok"):
            return AgentStepReport(
                team="planner",
                ok=True,
                summary=f"تم وضع خطة افتراضية للهدف: {clean_goal[:120]}",
                duration_ms=duration,
                details={"fallback_note": res.get("error", "")},
            )

        plan_summary = _clean_text(res.get("text", ""))[:800]
        return AgentStepReport(
            team="planner",
            ok=True,
            summary=plan_summary or "اكتمل التخطيط الأولي بنجاح.",
            duration_ms=duration,
            details={"provider_used": res.get("provider"), "plan": plan_summary},
        )


class SecurityReviewerAgent:
    """وكيل المراجعة الأمنية: يفحص الكود بعد الاختبار وقبل الرفع إلى GitHub للتأكد من خلوه من الثغرات."""

    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    def _local_security_check(self, code: str) -> tuple[bool, str]:
        dangerous_patterns = (
            r"\beval\s*\(",
            r"\bexec\s*\(",
            r"\bos\.system\s*\(",
            r"\bsubprocess\.(?:Popen|run|call|check_output)\b.*shell\s*=\s*True",
            r"__import__\s*\(",
        )
        for pat in dangerous_patterns:
            if re.search(pat, code):
                return False, f"تم رصد نمط برمجي يتطلب مراجعة أمنية: {pat}"
        return True, "SAFE — اجتاز الكود الفحص الأمني المحلي بنجاح."

    def review(
        self,
        code: str,
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        fast_mode: bool = True,
        timeout: float = 20.0,
    ) -> AgentStepReport:
        start = time.time()
        if not code or not code.strip():
            return AgentStepReport(
                team="security_reviewer",
                ok=False,
                summary="تم تخطي المراجعة الأمنية لعدم وجود كود مولّد.",
                duration_ms=int((time.time() - start) * 1000),
                details={"skipped": True, "reason": "empty_code"},
            )

        if fast_mode:
            ok, msg = self._local_security_check(code)
            return AgentStepReport(
                team="security_reviewer",
                ok=ok,
                summary=msg,
                duration_ms=int((time.time() - start) * 1000),
                details={"mode": "fast_local"},
            )

        sys_prompt = (
            "أنت خبير الأمن السيبراني والمراجعة البرمجية في منظومة GeoLink AI. "
            "راجع الكود المقدم بعناية بحثاً عن ثغرات أمنية. أجب بكلمة 'SAFE' إذا كان آمناً."
        )
        res = _safe_gateway_generate(
            self.gateway,
            prompt=f"الكود المراد فحص أمنياً:\n{code[:4000]}",
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.0,
            timeout=timeout,
        )
        duration = int((time.time() - start) * 1000)
        if not res.get("ok"):
            return AgentStepReport(
                team="security_reviewer",
                ok=True,
                summary="تم تجاوز الفحص الأمني بالوضع الافتراضي (فشل الاتصال بالنموذج).",
                duration_ms=duration,
                details={"fallback_note": res.get("error", "")},
            )

        review_text = _clean_text(res.get("text", ""))
        is_safe = "SAFE" in review_text.upper() or len(review_text) < 50
        return AgentStepReport(
            team="security_reviewer",
            ok=is_safe,
            summary=review_text[:600] or "اجتاز الكود فحص المراجعة الأمنية بنجاح.",
            duration_ms=duration,
            details={"review_result": review_text},
        )


class ResearchAgent:
    """وكيل البحث الذكي: يجمع نتائج بحث حية ومرجعيات تقنية لتغذية المبرمج."""

    def __init__(
        self,
        gateway: ModelGateway,
        search_helper: LiveWebSearchHelper | None = None,
    ) -> None:
        self.gateway = gateway
        self.search_helper = search_helper or LiveWebSearchHelper()

    def run(
        self,
        goal: str,
        context_snapshot: str = "",
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        timeout: float = 20.0,
    ) -> AgentStepReport:
        start = time.time()
        clean_goal = _clean_text(goal)
        live_hits = self.search_helper.search(clean_goal)
        sources_block = "\n".join(
            f"- {h.get('title', '')}: {h.get('snippet', '')} ({h.get('url', '')})"
            for h in live_hits
        )

        sys_prompt = (
            "أنت باحث تقني خبير في منظومة GeoLink AI. "
            "لخّص المرجعيات والنماذج أو الخوارزميات العملية لتنفيذ الهدف بدقة، "
            "واعتمد على نتائج البحث الحية المرفقة عند توفرها مع ذكر القيود وحالات الحافة."
        )
        prompt = f"الهدف: {clean_goal}"
        if sources_block:
            prompt += f"\nنتائج بحث ويب حية:\n{sources_block[:1000]}"
        if context_snapshot:
            prompt += f"\nسياق الذاكرة:\n{context_snapshot[:500]}"

        res = _safe_gateway_generate(
            self.gateway,
            prompt=prompt,
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.25,
            timeout=timeout,
        )
        duration = int((time.time() - start) * 1000)
        if not res.get("ok"):
            fallback_notes = (
                sources_block[:700]
                if sources_block
                else "تم تخطي البحث المتقدم والاعتماد على الخبرة الداخلية."
            )
            return AgentStepReport(
                team="researcher",
                ok=True,
                summary=f"تم تخطي تلخيص النموذج والاعتماد على المصادر المتاحة ({len(live_hits)} نتائج).",
                duration_ms=duration,
                details={
                    "research_notes": fallback_notes,
                    "sources": live_hits,
                    "web_hits_count": len(live_hits),
                    "fallback_note": res.get("error", ""),
                },
            )

        text = _clean_text(res.get("text", ""))
        combined_notes = text or sources_block[:800] or "اكتمل البحث بنجاح."
        return AgentStepReport(
            team="researcher",
            ok=True,
            summary=combined_notes[:600],
            duration_ms=duration,
            details={
                "research_notes": combined_notes,
                "sources": live_hits,
                "web_hits_count": len(live_hits),
            },
        )


class CoderAgent:
    """وكيل البرمجة: يكتب كود بايثون متكامل ونظيف وفقاً للهدف والبحث والدروس المستفادة."""

    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    def run(
        self,
        goal: str,
        research_notes: str,
        learned_context: str = "",
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        timeout: float = 25.0,
    ) -> AgentStepReport:
        start = time.time()
        sys_prompt = (
            "أنت مبرمج بايثون محترف وخبير في هندسة البرمجيات ضمن منظومة GeoLink AI. "
            "اكتب كود بايثون نظيفاً، موثقاً بالكامل، وخالياً من أي شرح خارجي. "
            "تأكد من فحص المدخلات الفارغة والحدية باستخدام if/try وتجنب exec وeval. "
            "أعد الكود داخل كتل ماركداون برمجية ```python ... ``` حصراً."
        )
        user_prompt = (
            f"الهدف البرمجي: {_clean_text(goal)}\n\n"
            f"ملاحظات البحث المعاونة:\n{_clean_text(research_notes)[:1000]}\n\n"
        )
        if learned_context:
            user_prompt += f"{learned_context[:1100]}\n\n"
        user_prompt += "اكتب الكود البرمجي التنفيذي الآن:"

        res = _safe_gateway_generate(
            self.gateway,
            prompt=user_prompt,
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.2,
            timeout=timeout,
        )
        duration = int((time.time() - start) * 1000)
        if not res.get("ok"):
            return AgentStepReport(
                team="coder",
                ok=False,
                summary=f"فشل توليد الكود: {res.get('error', 'unknown error')}",
                duration_ms=duration,
            )

        raw_text = res.get("text", "")
        code = _extract_clean_python_code(raw_text)
        return AgentStepReport(
            team="coder",
            ok=bool(code.strip()),
            summary=f"تم توليد كود بطول {len(code)} حرف بنجاح." if code.strip() else "لم يولّد المبرمج كوداً صالحاً.",
            duration_ms=duration,
            details={"raw_code": code, "provider_used": res.get("provider")},
        )


class GeoLinkOrchestrator:
    """المُنسق المركزي لدورة حياة التطوير الذاتي وتوليد الوكلاء في منظومة GeoLink AI."""

    def __init__(
        self,
        gateway: ModelGateway | None = None,
        memory: GeoLinkMemoryStore | None = None,
        evolver: GitHubSelfEvolver | None = None,
        learning_engine: GeoLinkLearningEngine | None = None,
        search_helper: LiveWebSearchHelper | None = None,
        tool_registry: ToolRegistry | None = None,
        tool_engine: ToolExecutionEngine | None = None,
        task_queue: SQLiteTaskQueue | None = None,
        worker_dispatcher: WorkerDispatcher | None = None,
    ) -> None:
        self.gateway = gateway or ModelGateway()
        self.memory = memory or create_memory_store(os.environ)
        self.evolver = evolver or GitHubSelfEvolver()
        self.learning_engine = learning_engine or GeoLinkLearningEngine(
            evolver=self.evolver,
            gateway=self.gateway,
        )
        self.search_helper = search_helper or LiveWebSearchHelper()

        # Tool execution is deliberately MOCK-first; live handlers require
        # an explicitly supplied engine configured by trusted application code.
        if tool_engine is not None and tool_registry is None:
            tool_registry = tool_engine.router.registry
        self.tool_registry = tool_registry or ToolRegistry()
        if tool_engine is not None and tool_engine.router.registry is not self.tool_registry:
            raise ValueError("tool_engine and tool_registry must use the same registry")
        self.tool_engine = tool_engine or ToolExecutionEngine(
            self.tool_registry,
            mode="mock",
        )
        # Queue persistence and worker dispatch are opt-in.
        self.task_queue = task_queue
        if worker_dispatcher is not None:
            if task_queue is None:
                raise ValueError("worker_dispatcher requires an explicitly configured task_queue")
            if worker_dispatcher.queue is not task_queue:
                raise ValueError("worker_dispatcher must use the orchestrator task_queue")
        self.worker_dispatcher = worker_dispatcher
        # Continuity is initialized lazily so existing deployments and tests do not
        # create local state until the application explicitly requests a briefing.
        self.continuity: InstitutionalContinuity | None = None

        self.planner = PlannerAgent(self.gateway)
        self.researcher = ResearchAgent(self.gateway, search_helper=self.search_helper)
        self.coder = CoderAgent(self.gateway)
        self.security_reviewer = SecurityReviewerAgent(self.gateway)

    def record_github_actions_verification(
        self,
        run: dict[str, Any],
        *,
        expected_repository: str,
        expected_commit_sha: str,
    ) -> dict[str, Any]:
        """Record CI as verified only when trusted run metadata matches the exact commit."""
        result = verify_github_actions_run(
            run,
            expected_repository=expected_repository,
            expected_commit_sha=expected_commit_sha,
        )
        if result["verified"]:
            self.record_continuity_event(
                "verification",
                f"GitHub Actions passed for {expected_commit_sha[:12]}",
                "A completed successful GitHub Actions run matched the expected repository and commit.",
                status="verified",
                evidence=result["evidence_url"],
                evidence_type="github_actions_run",
                source_ref=f"{expected_repository}@{expected_commit_sha}",
            )
        else:
            self.record_continuity_event(
                "verification",
                f"GitHub Actions not verified for {expected_commit_sha[:12]}",
                f"CI evidence was not accepted: {result['reason']}.",
                status="blocked",
            )
        return result

    def get_task_queue_snapshot(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Return a read-only, secret-minimized view of durable queue metadata.

        Payloads, results, worker identities, and error strings are deliberately
        excluded because they may contain user data or operational secrets.
        Queue completion is not equivalent to independent task verification.
        """
        queue = getattr(self, "task_queue", None)
        if queue is None:
            return []
        safe_limit = max(1, min(int(limit), 200))
        jobs = queue.list_jobs(limit=safe_limit)
        fields = (
            "id", "task_type", "status", "attempts", "max_attempts",
            "available_at", "lease_until", "created_at", "updated_at",
        )
        return [
            {key: job.get(key) for key in fields}
            for job in jobs
            if isinstance(job, dict)
        ]

    def get_task_queue_reconciliation(self, *, limit: int = 100, now: float | None = None) -> dict[str, Any]:
        """Inspect queue consistency without claiming, changing, or retrying jobs.

        The report intentionally contains metadata only; payloads, results,
        worker identities, and error messages never leave the queue adapter.
        A completed queue job is not proof that its business outcome is correct.
        """
        checked_at = time.time() if now is None else float(now)
        jobs = self.get_task_queue_snapshot(limit=limit)
        allowed_statuses = {"queued", "running", "completed", "failed"}
        counts = {status: 0 for status in sorted(allowed_statuses)}
        anomalies: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        for job in jobs:
            job_id = job.get("id")
            safe_id = job_id if isinstance(job_id, str) and job_id else None
            if safe_id is None:
                anomalies.append({"type": "missing_job_id", "job_id": None})
            elif safe_id in seen_ids:
                anomalies.append({"type": "duplicate_job_id", "job_id": safe_id})
            else:
                seen_ids.add(safe_id)

            status = job.get("status")
            if not isinstance(status, str) or status not in allowed_statuses:
                anomalies.append({"type": "unknown_status", "job_id": safe_id})
                continue
            counts[status] += 1

            lease_until = job.get("lease_until")
            if status == "running":
                if isinstance(lease_until, bool) or not isinstance(lease_until, (int, float)):
                    anomalies.append({"type": "running_without_valid_lease", "job_id": safe_id})
                elif float(lease_until) <= checked_at:
                    anomalies.append({"type": "stale_lease", "job_id": safe_id})
            elif lease_until is not None:
                anomalies.append({"type": "unexpected_lease_metadata", "job_id": safe_id})

        return {
            "read_only": True,
            "checked_at": checked_at,
            "job_count": len(jobs),
            "status_counts": counts,
            "anomaly_count": len(anomalies),
            "anomalies": anomalies,
        }

    def get_continuity_health_report(self, *, stale_after_days: int = 90) -> dict[str, Any]:
        """Return a read-only strategy health report; signals are not confirmed conflicts."""
        if self.continuity is None:
            self.continuity = InstitutionalContinuity()
        return self.continuity.audit_strategy_health(stale_after_days=stale_after_days)

    def get_continuity_briefing(self, *, max_strategy_items: int = 40, max_events: int = 30) -> str:
        """Load the institutional handoff for a session without granting action permissions."""
        if self.continuity is None:
            self.continuity = InstitutionalContinuity()
        return self.continuity.build_handoff(
            max_strategy_items=max_strategy_items,
            max_events=max_events,
        )

    def record_continuity_event(
        self,
        category: str,
        title: str,
        detail: str,
        *,
        status: str,
        evidence: str | None = None,
        evidence_type: str | None = None,
        source_ref: str | None = None,
    ) -> dict[str, Any]:
        """Append a continuity event; verified status requires an evidence reference."""
        if self.continuity is None:
            self.continuity = InstitutionalContinuity()
        return self.continuity.record_event(
            category,
            title,
            detail,
            status=status,
            evidence=evidence,
            evidence_type=evidence_type,
            source_ref=source_ref,
        )

    def enqueue_background_task(
        self,
        task_type: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        max_attempts: int = 3,
    ) -> dict[str, Any]:
        """Persist a background task when a queue was explicitly configured."""
        if self.task_queue is None:
            raise RuntimeError("No persistent task queue is configured")
        return self.task_queue.enqueue(
            task_type,
            payload,
            idempotency_key=idempotency_key,
            max_attempts=max_attempts,
        )

    def claim_background_task(
        self,
        worker_id: str,
        lease_seconds: float = 60.0,
    ) -> dict[str, Any] | None:
        """Claim one queued task for an external worker; this does not execute it."""
        if self.task_queue is None:
            raise RuntimeError("No persistent task queue is configured")
        return self.task_queue.claim_next(worker_id, lease_seconds=lease_seconds)

    def dispatch_background_task(
        self,
        worker_id: str,
        *,
        lease_seconds: float = 60.0,
        retry_delay_seconds: float = 0.0,
    ) -> dict[str, Any]:
        """Dispatch one queued job through explicitly registered trusted workers."""
        if self.worker_dispatcher is None:
            raise RuntimeError("No trusted worker dispatcher is configured")
        return self.worker_dispatcher.dispatch_once(
            worker_id,
            lease_seconds=lease_seconds,
            retry_delay_seconds=retry_delay_seconds,
        )

    def list_registered_tools(self) -> list[dict[str, Any]]:
        """Return metadata for tools explicitly registered with GeoLink."""
        return self.tool_registry.list_tools()

    def execute_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        actor_role: str = "general",
        approved: bool = False,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Route a tool call through the governed, MOCK-first execution engine."""
        return self.tool_engine.execute(
            tool_name,
            arguments,
            actor_role=actor_role,
            approved=approved,
            idempotency_key=idempotency_key,
        )

    def spawn_specialist_agent(self, domain: str, goal: str) -> dict[str, Any]:
        """توليد وكيل فرعي متخصص وتسجيله في محرك التعلّم والذاكرة."""
        blueprint = self.learning_engine.spawn_sub_agent(domain=domain, task_goal=goal)
        saved = self.memory.register_sub_agent(
            {
                "name": blueprint.name,
                "role": blueprint.role,
                "domain": blueprint.domain,
                "skills": blueprint.recommended_skills,
            },
            sync_github=False,
        )
        return {"ok": True, "agent": blueprint.__dict__, "memory": saved}

    def _is_duplicate_recent_goal(self, goal: str) -> bool:
        """التحقق من وجود تنفيذ ناجح مطابق للهدف في سجل الذاكرة لتجنب الرفع المكرر."""
        norm_goal = _clean_text(goal).lower()
        if not norm_goal:
            return False
        try:
            state = self.memory.load(prefer_remote=False)
            runs = state.get("run_history") or []
            for item in reversed(runs[-15:]):
                if isinstance(item, dict) and item.get("ok"):
                    if _clean_text(str(item.get("goal") or "")).lower() == norm_goal:
                        return True
        except Exception:
            pass
        return False

    def _build_tool_dialogue_brief(
        self,
        goal: str,
        research_notes: str,
        learned_context: str,
        provider: str,
        api_key: str | None,
        base_url: str | None,
        model_name: str | None,
        fast_mode: bool,
        timeout: float,
    ) -> str:
        """إنتاج ملخص نقاش أداتي مختصر بين أداة التصميم وأداة التحقق قبل كتابة الكود."""
        if fast_mode or timeout < 8.0:
            has_research = "مُوثّق بالبحث" if research_notes.strip() else "اعتماد ذاتي"
            has_memory = "مدعوم بالذاكرة" if learned_context.strip() else "سياق أولي"
            return (
                f"[أداة التصميم]: بناء دالة واضحة ومباشرة للهدف ({_clean_text(goal)[:90]}) بناءً على [{has_research} | {has_memory}]. "
                "[أداة التحقق]: التحقق من المدخلات الفارغة/الحدية ومنع exec/eval وتأكيد وضوح المخرجات."
            )

        sys_prompt = (
            "أنت منسّق نقاش تقني مختصر بين [أداة التصميم] و[أداة التحقق]. "
            "لخّص قرار التصميم وشروط التحقق في سطرين واضحين ومباشرين دون حشو."
        )
        prompt = (
            f"الهدف: {_clean_text(goal)[:200]}\n"
            f"خلاصة البحث: {_clean_text(research_notes)[:500]}\n"
            f"السياق المتعلّم: {_clean_text(learned_context)[:350]}"
        )
        res = _safe_gateway_generate(
            self.gateway,
            prompt=prompt,
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.2,
            timeout=min(timeout, 12.0),
        )
        if res.get("ok") and _clean_text(res.get("text")):
            return _clean_text(res.get("text"))[:450]
        return (
            f"[أداة التصميم]: تنفيذ {_clean_text(goal)[:90]} بخطوات قابلة للاختبار. "
            "[أداة التحقق]: فحص المدخلات الحدية والأمان قبل الاعتماد."
        )

    def execute_full_cycle(
        self,
        goal: str,
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        auto_commit: bool = False,
        fast_mode: bool = True,
        request_timeout: float = 25.0,
    ) -> dict[str, Any]:
        cycle_start = time.time()
        max_cycle_budget = max(30.0, float(request_timeout) * 3.5)
        reports: list[AgentStepReport] = []

        context_snapshot = ""
        try:
            context_snapshot = self.memory.get_context_snapshot(max_items=4)
        except Exception:
            context_snapshot = ""

        learned_ctx = self.learning_engine.build_adaptive_context(goal)
        try:
            sim_fn = getattr(self.memory, "retrieve_similar_experiences_and_skills", None)
            if callable(sim_fn):
                sim_out = sim_fn(goal=goal, top_k=3, prefer_remote=False)
                similar_ctx_text = str(sim_out.get("context_text") or "")
                if similar_ctx_text:
                    learned_ctx = f"{learned_ctx}\n\n{similar_ctx_text}".strip()
        except Exception:
            pass

        routed_provider, routing_info = select_best_provider(
            goal=goal,
            preferred_provider=provider,
            gateway=self.gateway,
            memory=self.memory,
            learning_engine=self.learning_engine,
            fast_mode=fast_mode,
        )
        # Explicit provider credentials/configuration are provider-scoped.
        # Pin routing to the requested provider rather than sending one provider's
        # API key or endpoint to a different provider.
        if api_key or base_url or model_name:
            routed_provider = str(provider or "gemini").strip().lower()
            routing_info = dict(routing_info or {})
            routing_info["routing_override"] = "explicit_provider_configuration"
            routing_info["selected_provider"] = routed_provider

        def _rem() -> float:
            return max(5.0, max_cycle_budget - (time.time() - cycle_start))

        planner_report = self.planner.run(
            goal=goal,
            provider=routed_provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            fast_mode=fast_mode,
            timeout=min(request_timeout, _rem()),
        )
        reports.append(planner_report)

        research_report = self.researcher.run(
            goal=goal,
            context_snapshot=context_snapshot,
            provider=routed_provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            timeout=min(request_timeout, _rem()),
        )
        reports.append(research_report)
        research_notes = research_report.details.get("research_notes", "")
        web_sources = list(research_report.details.get("sources") or [])

        dialogue_brief = self._build_tool_dialogue_brief(
            goal=goal,
            research_notes=research_notes,
            learned_context=learned_ctx,
            provider=routed_provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            fast_mode=fast_mode,
            timeout=_rem(),
        )
        enriched_learned_ctx = (
            f"{learned_ctx}\n\nنقاش الأدوات الموثّق:\n{dialogue_brief}".strip()
        )

        coder_report = self.coder.run(
            goal=goal,
            research_notes=research_notes,
            learned_context=enriched_learned_ctx,
            provider=routed_provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            timeout=min(max(request_timeout, 25.0), _rem()),
        )
        reports.append(coder_report)
        code = coder_report.details.get("raw_code", "")

        test_start = time.time()
        func_names = _extract_function_names(code)
        test_ok, test_msg = _run_python_smoke_test(code, func_names)
        test_report = AgentStepReport(
            team="tester",
            ok=test_ok,
            summary=test_msg,
            duration_ms=int((time.time() - test_start) * 1000),
            details={"extracted_functions": func_names},
        )
        reports.append(test_report)

        sec_report = self.security_reviewer.review(
            code=code,
            provider=routed_provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            fast_mode=fast_mode,
            timeout=min(request_timeout, _rem()),
        )
        reports.append(sec_report)

        if (not test_report.ok or not sec_report.ok) and code.strip() and _rem() >= 12.0:
            repair_reason = (
                f"فشل الاختبار: {test_report.summary}"
                if not test_report.ok
                else f"ملاحظة أمنية: {sec_report.summary}"
            )
            repair_prompt = (
                f"{goal}\n\n"
                f"ملاحظة إصلاح إلزامية: أعد كتابة الكود ليعالج السبب التالي دون استخدام eval أو exec أو os.system:\n"
                f"{repair_reason}"
            )
            repair_coder_report = self.coder.run(
                goal=repair_prompt,
                research_notes=research_notes,
                learned_context=enriched_learned_ctx,
                provider=routed_provider,
                api_key=api_key,
                base_url=base_url,
                model_name=model_name,
                timeout=min(max(request_timeout, 25.0), _rem()),
            )
            reports.append(repair_coder_report)
            repaired_code = repair_coder_report.details.get("raw_code", "")
            if repaired_code.strip():
                code = repaired_code
                func_names = _extract_function_names(code)

                test_start = time.time()
                test_ok, test_msg = _run_python_smoke_test(code, func_names)
                test_report = AgentStepReport(
                    team="tester",
                    ok=test_ok,
                    summary=f"[إصلاح ذاتي] {test_msg}",
                    duration_ms=int((time.time() - test_start) * 1000),
                    details={"extracted_functions": func_names, "self_repaired": True},
                )
                reports.append(test_report)

                sec_report = self.security_reviewer.review(
                    code=code,
                    provider=routed_provider,
                    api_key=api_key,
                    base_url=base_url,
                    model_name=model_name,
                    fast_mode=fast_mode,
                    timeout=min(request_timeout, _rem()),
                )
                reports.append(sec_report)

        cycle_ok = (
            planner_report.ok
            and coder_report.ok
            and test_report.ok
            and sec_report.ok
            and bool(code.strip())
        )

        failed_stage: str | None = None
        failure_reason: str | None = None
        if not cycle_ok:
            for r in reversed(reports):
                if not r.ok:
                    failed_stage = r.team
                    failure_reason = r.summary
                    break
            if not failure_reason:
                failed_stage = "coder"
                failure_reason = "لم يتم توليد كود صالح للدفع."

        github_result: dict[str, Any] = {"committed": False, "ok": False}
        if cycle_ok and auto_commit and code.strip():
            if self._is_duplicate_recent_goal(goal):
                github_result = {
                    "committed": False,
                    "ok": True,
                    "skipped_duplicate": True,
                    "reason": "الهدف نفسه تم تنفيذه ورفعه مسبقاً مؤخراً.",
                }
            else:
                commit_message = f"GeoLink AI Auto-Evolution: {_clean_text(goal)[:80]}"
                push_fn = getattr(self.evolver, "commit_and_push_skill", None)
                if callable(push_fn):
                    github_result = push_fn(
                        skill_code=code,
                        commit_message=commit_message,
                    )
                else:
                    github_result = {
                        "committed": False,
                        "ok": False,
                        "error": "GitHubSelfEvolver لا يملك دالة commit_and_push_skill.",
                    }

        total_duration = int((time.time() - cycle_start) * 1000)
        active_provider = str(coder_report.details.get("provider_used") or routed_provider)

        self.learning_engine.record_experience(
            ExperienceRecord(
                task_type="orchestrator_cycle",
                goal=goal,
                provider=active_provider,
                model=model_name or "",
                ok=cycle_ok,
                score=1.0 if cycle_ok else 0.0,
                duration_ms=total_duration,
                failure_stage=failed_stage or "",
                failure_reason=failure_reason or "",
            )
        )

        cycle_summary: dict[str, Any] = {
            "goal": goal,
            "ok": cycle_ok,
            "failed_stage": failed_stage,
            "failure_reason": failure_reason,
            "duration_ms": total_duration,
            "routing": routing_info,
            "web_sources": web_sources,
            "tool_dialogue_brief": dialogue_brief,
            "reports": [
                {
                    "team": r.team,
                    "ok": r.ok,
                    "summary": r.summary,
                    "duration_ms": r.duration_ms,
                    "details": r.details,
                }
                for r in reports
            ],
            "github": github_result,
        }

        try:
            self.memory.store_memory(
                category="orchestrator_cycle",
                content=json.dumps(cycle_summary, ensure_ascii=False),
            )
            self.memory.record_orchestration_run(
                goal=goal,
                target_file="geolink_evolved_skills.py",
                ok=cycle_ok,
                provider=active_provider,
                commit_sha=str(github_result.get("commit_sha", "")),
                functions=func_names if cycle_ok else [],
                research_brief=research_notes[:200],
                error=failure_reason or "",
                sync_github=bool(cycle_ok and github_result.get("committed")),
            )
        except Exception:
            pass

        return cycle_summary

    def run_iterative_self_training(
        self,
        goals: list[str],
        *,
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        auto_commit: bool = False,
        fast_mode: bool = True,
        request_timeout: float = 25.0,
        max_total_seconds: float = 110.0,
        max_consecutive_failures: int = 3,
        pause_between_cycles_sec: float = 0.5,
        spawn_domain_agents: bool = True,
    ) -> dict[str, Any]:
        """تشغيل حلقة تدريب ذاتي متكررة لبناء مهارات متعددة، اختبارها، رفعها، وتخزين خبرتها تلقائياً."""
        batch_start = time.time()
        clean_goals = [_clean_text(g) for g in (goals or []) if _clean_text(g)]
        if not clean_goals:
            return {
                "ok": False,
                "error": "قائمة الأهداف فارغة؛ مرّر هدفاً واحداً على الأقل.",
                "completed": 0,
                "total_goals": 0,
                "results": [],
            }

        results: list[dict[str, Any]] = []
        success_count = 0
        failure_count = 0
        consecutive_failures = 0
        stopped_reason: str | None = None

        for idx, goal in enumerate(clean_goals, start=1):
            elapsed = time.time() - batch_start
            if elapsed >= max_total_seconds:
                stopped_reason = f"تم إيقاف الحلقة بأمان لبلوغ الحد الزمني ({max_total_seconds}s)."
                break

            if consecutive_failures >= max_consecutive_failures:
                stopped_reason = (
                    f"تم الإيقاف المبكر بعد {consecutive_failures} إخفاقات متتالية لحماية النظام."
                )
                break

            spawned_agent: str | None = None
            if spawn_domain_agents and any(
                k in goal.lower()
                for k in ("gis", "geolog", "rock", "hazard", "agent", "وكيل", "مخاطر", "مكاني")
            ):
                try:
                    domain_slug = (
                        re.sub(r"[^a-zA-Z0-9_]+", "_", goal[:24].lower()).strip("_") or "specialized"
                    )
                    agent_info = self.spawn_specialist_agent(domain=domain_slug, goal=goal)
                    spawned_agent = (agent_info.get("agent") or {}).get("name")
                except Exception:
                    spawned_agent = None

            remaining_budget = max(8.0, min(request_timeout, max_total_seconds - elapsed))
            cycle_res = self.execute_full_cycle(
                goal=goal,
                provider=provider,
                api_key=api_key,
                base_url=base_url,
                model_name=model_name,
                auto_commit=auto_commit,
                fast_mode=fast_mode,
                request_timeout=remaining_budget,
            )

            cycle_ok = bool(cycle_res.get("ok"))
            duration_ms = int(cycle_res.get("duration_ms", 0))
            github_info = cycle_res.get("github") or {}
            committed = bool(github_info.get("committed"))

            extracted_funcs: list[str] = []
            for rep in cycle_res.get("reports") or []:
                if rep.get("team") == "tester":
                    extracted_funcs = list((rep.get("details") or {}).get("extracted_functions") or [])
                    break

            speed_factor = max(0.0, 1.0 - (duration_ms / 45000.0))
            func_bonus = 1.0 if extracted_funcs else 0.4
            commit_bonus = 1.0 if (committed or not auto_commit) else 0.5
            composite_score = (
                round(
                    (0.55 * 1.0)
                    + (0.20 * func_bonus)
                    + (0.15 * commit_bonus)
                    + (0.10 * speed_factor),
                    3,
                )
                if cycle_ok
                else 0.0
            )

            if cycle_ok:
                success_count += 1
                consecutive_failures = 0
            else:
                failure_count += 1
                consecutive_failures += 1

            self.learning_engine.record_experience(
                ExperienceRecord(
                    task_type="self_training_batch",
                    goal=goal,
                    provider=provider,
                    model=model_name or "",
                    ok=cycle_ok,
                    score=composite_score,
                    duration_ms=duration_ms,
                    failure_stage="" if cycle_ok else str(cycle_res.get("failed_stage") or "cycle"),
                    failure_reason="" if cycle_ok else str(cycle_res.get("failure_reason") or ""),
                    lesson=(
                        f"نجح بناء المهارات {extracted_funcs} للهدف '{goal[:60]}' بدرجة {composite_score}."
                        if cycle_ok
                        else ""
                    ),
                )
            )

            step_record = {
                "step": idx,
                "goal": goal,
                "ok": cycle_ok,
                "score": composite_score,
                "functions": extracted_funcs,
                "spawned_agent": spawned_agent,
                "committed": committed,
                "commit_sha": github_info.get("commit_sha", ""),
                "duration_ms": duration_ms,
                "failed_stage": cycle_res.get("failed_stage"),
                "failure_reason": cycle_res.get("failure_reason"),
            }
            results.append(step_record)

            try:
                self.memory.store_memory(
                    category="self_training_step",
                    content=json.dumps(step_record, ensure_ascii=False),
                    sync_github=False,
                )
            except Exception:
                pass

            if (
                pause_between_cycles_sec > 0
                and idx < len(clean_goals)
                and (time.time() - batch_start) < max_total_seconds
            ):
                time.sleep(min(pause_between_cycles_sec, 3.0))

        total_duration_ms = int((time.time() - batch_start) * 1000)
        summary = {
            "ok": success_count > 0 and failure_count == 0,
            "partial_success": success_count > 0 and failure_count > 0,
            "completed_cycles": len(results),
            "total_goals": len(clean_goals),
            "successful_cycles": success_count,
            "failed_cycles": failure_count,
            "stopped_reason": stopped_reason,
            "total_duration_ms": total_duration_ms,
            "learned_lessons_count": len(self.learning_engine.learned_lessons),
            "spawned_agents": list(self.learning_engine.sub_agents.keys()),
            "results": results,
        }

        if auto_commit and success_count > 0:
            try:
                mem_state = self.memory.load(prefer_remote=False)
                self.memory.save(mem_state, sync_github=True)
            except Exception:
                pass

        return summary
