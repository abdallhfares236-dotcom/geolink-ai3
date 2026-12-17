from __future__ import annotations

import json
import os
import re
import time
from typing import Any
from urllib.parse import quote_plus, unquote
import urllib.request

from geolink_learning_engine import ExperienceRecord
from geolink_orchestrator import GeoLinkOrchestrator, _clean_text, _extract_function_names


COMMAND_PREFIXES = (
    "تعلم من الويب:",
    "تعلم من الويب",
    "ابحث وتعلم:",
    "ابحث وتعلم",
    "ناقش الأدوات:",
    "ناقش الادوات:",
    "تعلم مستمر:",
    "تعلم مستمر",
    "learn web:",
    "tool dialogue:",
)


def parse_agent_learning_command(command_text: str) -> dict[str, Any]:
    """تحليل أمر الوكيل واستخراج نوع التعلّم، الهدف، وعدد الدورات المطلوبة."""
    raw = _clean_text(command_text)
    if not raw:
        return {
            "action": "invalid",
            "mode": "web_and_tools",
            "goal": "",
            "cycles": 1,
            "error": "الأمر فارغ؛ اكتب هدفاً واضحاً للوكيل.",
        }

    low = raw.lower()
    if low in {"حالة التعلم", "تقرير التعلم", "learning status", "status"}:
        return {
            "action": "status",
            "mode": "status",
            "goal": raw,
            "cycles": 0,
        }

    cycles = 1
    cycle_match = re.search(r"(?:دورات|مرات|حلقات|cycles?)\s*[:=]?\s*(\d{1,2})", raw, flags=re.IGNORECASE)
    if cycle_match:
        cycles = max(1, min(8, int(cycle_match.group(1))))

    mode = "web_and_tools"
    if "ناقش" in raw or "الأدوات" in raw or "الادوات" in raw or "dialogue" in low:
        mode = "tools_dialogue"
    elif "ويب" in raw or "بحث" in raw or "web" in low:
        mode = "web_research"

    cleaned_goal = raw
    for prefix in COMMAND_PREFIXES:
        if cleaned_goal.lower().startswith(prefix.lower()):
            cleaned_goal = cleaned_goal[len(prefix) :].strip(" :-–—")
            break

    cleaned_goal = re.sub(
        r"\b(?:دورات|مرات|حلقات|cycles?)\s*[:=]?\s*\d{1,2}\b",
        "",
        cleaned_goal,
        flags=re.IGNORECASE,
    ).strip(" :-–—،,")

    if not cleaned_goal:
        cleaned_goal = raw

    return {
        "action": "run_learning",
        "mode": mode,
        "goal": cleaned_goal,
        "cycles": cycles,
    }


class WebSearchProvider:
    """مزود بحث ويب حي خفيف (يدعم Tavily وSerper وDuckDuckGo مع تخزين مؤقت)."""

    def __init__(self, timeout: float = 8.0, max_results: int = 5) -> None:
        self.timeout = max(3.0, float(timeout))
        self.max_results = max(1, min(8, int(max_results)))
        self._cache: dict[str, tuple[float, list[dict[str, str]]]] = {}

    def search(self, query: str, ttl_sec: float = 900.0) -> list[dict[str, str]]:
        clean_q = _clean_text(query)
        if not clean_q:
            return []

        now = time.time()
        cached = self._cache.get(clean_q)
        if cached and (now - cached[0]) < ttl_sec:
            return cached[1]

        results: list[dict[str, str]] = []
        tavily_key = os.getenv("TAVILY_API_KEY", "").strip()
        serper_key = os.getenv("SERPER_API_KEY", "").strip()

        try:
            if tavily_key:
                results = self._search_tavily(clean_q, tavily_key)
            elif serper_key:
                results = self._search_serper(clean_q, serper_key)
            else:
                results = self._search_duckduckgo(clean_q)
        except Exception:
            results = []

        if results:
            self._cache[clean_q] = (now, results)
        return results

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
            "https://api.tavily.com/search",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [
            {
                "title": _clean_text(item.get("title", "")),
                "snippet": _clean_text(item.get("content", ""))[:260],
                "url": str(item.get("url", ""))[:160],
            }
            for item in (data.get("results") or [])[: self.max_results]
        ]

    def _search_serper(self, query: str, api_key: str) -> list[dict[str, str]]:
        payload = json.dumps({"q": query, "num": self.max_results}).encode("utf-8")
        req = urllib.request.Request(
            "https://google.serper.dev/search",
            data=payload,
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [
            {
                "title": _clean_text(item.get("title", "")),
                "snippet": _clean_text(item.get("snippet", ""))[:260],
                "url": str(item.get("link", ""))[:160],
            }
            for item in (data.get("organic") or [])[: self.max_results]
        ]

    def _search_duckduckgo(self, query: str) -> list[dict[str, str]]:
        url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (GeoLink-Learner/1.0)"},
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
            clean_snip = _clean_text(re.sub(r"<[^>]+>", "", raw_snip))[:260]
            m = re.search(r"uddg=([^&]+)", href)
            real_url = unquote(m.group(1)) if m else href
            if clean_title or clean_snip:
                parsed.append(
                    {
                        "title": clean_title,
                        "snippet": clean_snip,
                        "url": real_url[:160],
                    }
                )
        return parsed


class ContinuousWebToolLearner:
    """محرك تشغيل التعلّم المستمر من البحث في الويب والنقاش بين الأدوات عبر الأوامر."""

    def __init__(
        self,
        orchestrator: GeoLinkOrchestrator | None = None,
        search_provider: WebSearchProvider | None = None,
    ) -> None:
        self.orchestrator = orchestrator or GeoLinkOrchestrator()
        self.search_provider = search_provider or WebSearchProvider()

    def _run_web_research_step(
        self,
        goal: str,
        provider: str,
        api_key: str | None,
        base_url: str | None,
        model_name: str | None,
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        """جلب نتائج ويب حية ثم استخلاص معرفة تقنية مركّزة لتغذية دورة البناء."""
        live_hits = self.search_provider.search(goal)
        sources_text = "\n".join(
            f"- {h.get('title', '')}: {h.get('snippet', '')} ({h.get('url', '')})"
            for h in live_hits
        )

        sys_prompt = (
            "أنت باحث تقني في منظومة GeoLink AI. "
            "لخّص أفضل الممارسات والنماذج الرياضية أو الخوارزميات العملية لتنفيذ الهدف بدقة "
            "بالاعتماد على نتائج البحث الحية المرفقة، واذكر حالات الحافة والقيود الواقعية في نقاط موجزة."
        )
        prompt = (
            f"الموضوع المطلوب دراسته للتطوير البرمجي: {goal}\n"
            f"نتائج البحث الحية:\n{sources_text[:1200] if sources_text else 'لا توجد نتائج خارجية متاحة حالياً.'}\n\n"
            "قدّم ملخصاً تقنياً مركزاً يتضمن: (1) الفكرة/الخوارزمية، (2) المدخلات والمخرجات، "
            "(3) أهم الأخطاء المحتملة وكيفية تفاديها."
        )
        res = self.orchestrator.gateway.generate(
            prompt=prompt,
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.25,
            timeout=min(timeout, 20.0),
        )
        return {
            "ok": bool(res.get("ok")) or bool(live_hits),
            "hits_count": len(live_hits),
            "sources": live_hits,
            "notes": _clean_text(res.get("text", ""))[:1200] or sources_text[:900],
            "provider_used": res.get("provider", provider),
            "error": res.get("error", ""),
        }

    def _run_tool_dialogue_step(
        self,
        goal: str,
        research_notes: str,
        provider: str,
        api_key: str | None,
        base_url: str | None,
        model_name: str | None,
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        """إدارة نقاش تقني قصير بين أداة التخطيط/الأدوات وأداة المراجعة لاختيار أنسب تصميم."""
        context_snap = ""
        try:
            context_snap = self.orchestrator.memory.get_context_snapshot(max_items=4)
        except Exception:
            context_snap = ""

        sys_prompt = (
            "أنت منسّق حوار تقني بين الأدوات في منظومة GeoLink AI. "
            "أجرِ نقاشاً مختصراً ومباشراً بين: [أداة التصميم] و[أداة المراجعة والاختبار] "
            "حول أنسب دالة أو وكيل فرعي لتحقيق الهدف، مع تحديد شروط السلامة والاختبار."
        )
        prompt = (
            f"الهدف: {goal}\n"
            f"خلاصة البحث: {research_notes[:700]}\n"
            f"سياق الذاكرة: {context_snap[:400]}\n"
            "لخّص القرار النهائي للنقاش في سطرين واضحين."
        )
        res = self.orchestrator.gateway.generate(
            prompt=prompt,
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.2,
            timeout=min(timeout, 20.0),
        )
        return {
            "ok": bool(res.get("ok")),
            "dialogue_summary": _clean_text(res.get("text", ""))[:900],
            "provider_used": res.get("provider", provider),
            "error": res.get("error", ""),
        }

    def get_learning_status(self) -> dict[str, Any]:
        """إرجاع تقرير مختصر عن حالة التعلّم المستمر، الوكلاء الفرعيين، والذاكرة."""
        mem_state = self.orchestrator.memory.load(prefer_remote=False)
        engine = self.orchestrator.learning_engine
        return {
            "ok": True,
            "metrics": mem_state.get("metrics", {}),
            "learned_lessons_count": len(engine.learned_lessons),
            "recent_lessons": engine.learned_lessons[-5:],
            "spawned_agents": list(engine.sub_agents.keys()),
            "recent_skills": [s.get("name") for s in mem_state.get("skills_catalog", [])[-8:]],
        }

    def execute_command(
        self,
        command_text: str,
        *,
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        auto_commit: bool = False,
        fast_mode: bool = True,
        request_timeout: float = 25.0,
        max_total_seconds: float = 110.0,
    ) -> dict[str, Any]:
        """تنفيذ أمر تعلّم مستمر أو استعلام عن حالة التعلّم."""
        parsed = parse_agent_learning_command(command_text)
        if parsed["action"] == "invalid":
            return {"ok": False, "command": parsed, "error": parsed["error"]}
        if parsed["action"] == "status":
            status = self.get_learning_status()
            status["command"] = parsed
            return status

        batch_start = time.time()
        base_goal = parsed["goal"]
        cycles = parsed["cycles"]
        mode = parsed["mode"]
        cycle_results: list[dict[str, Any]] = []

        spawned_agent_name: str | None = None
        if any(k in base_goal.lower() for k in ("gis", "geolog", "rock", "hazard", "agent", "وكيل", "مخاطر", "مكاني")):
            try:
                domain_slug = re.sub(r"[^a-zA-Z0-9_]+", "_", base_goal[:24].lower()).strip("_") or "adaptive_domain"
                agent_res = self.orchestrator.spawn_specialist_agent(domain=domain_slug, goal=base_goal)
                spawned_agent_name = (agent_res.get("agent") or {}).get("name")
            except Exception:
                spawned_agent_name = None

        accumulated_knowledge = ""

        for idx in range(1, cycles + 1):
            elapsed = time.time() - batch_start
            if elapsed >= max_total_seconds:
                break

            remaining = max(8.0, min(request_timeout, max_total_seconds - elapsed))
            sub_goal = base_goal if idx == 1 else f"{base_goal} - تحسين وتوسيع (حلقة {idx})"

            web_info: dict[str, Any] = {"ok": True, "notes": "", "hits_count": 0}
            if mode in ("web_research", "web_and_tools"):
                web_info = self._run_web_research_step(
                    goal=sub_goal,
                    provider=provider,
                    api_key=api_key,
                    base_url=base_url,
                    model_name=model_name,
                    timeout=min(remaining, 20.0),
                )

            dialogue_info: dict[str, Any] = {"ok": True, "dialogue_summary": ""}
            if mode in ("tools_dialogue", "web_and_tools"):
                dialogue_info = self._run_tool_dialogue_step(
                    goal=sub_goal,
                    research_notes=web_info.get("notes", ""),
                    provider=provider,
                    api_key=api_key,
                    base_url=base_url,
                    model_name=model_name,
                    timeout=min(remaining, 20.0),
                )

            combined_ctx = "\n".join(
                part
                for part in (
                    f"[بحث]: {web_info.get('notes', '')}" if web_info.get("notes") else "",
                    f"[نقاش الأدوات]: {dialogue_info.get('dialogue_summary', '')}" if dialogue_info.get("dialogue_summary") else "",
                    f"[تراكم سابق]: {accumulated_knowledge[:500]}" if accumulated_knowledge else "",
                )
                if part
            )

            enriched_goal = f"{sub_goal}\nسياق البحث والنقاش:\n{combined_ctx[:900]}" if combined_ctx else sub_goal
            cycle_out = self.orchestrator.execute_full_cycle(
                goal=enriched_goal,
                provider=provider,
                api_key=api_key,
                base_url=base_url,
                model_name=model_name,
                auto_commit=auto_commit,
                fast_mode=fast_mode,
                request_timeout=remaining,
            )

            cycle_ok = bool(cycle_out.get("ok"))
            extracted_funcs: list[str] = []
            generated_code = ""
            for rep in cycle_out.get("reports") or []:
                team = rep.get("team")
                details = rep.get("details") or {}
                if team == "tester":
                    extracted_funcs = list(details.get("extracted_functions") or [])
                elif team == "coder":
                    generated_code = str(details.get("raw_code") or "")

            if not extracted_funcs and generated_code:
                extracted_funcs = _extract_function_names(generated_code)

            if cycle_ok:
                accumulated_knowledge = (
                    f"{accumulated_knowledge}\nالحلقة {idx} أنجزت {extracted_funcs} لـ '{base_goal[:60]}'."
                ).strip()[-1200:]

            self.orchestrator.learning_engine.record_experience(
                ExperienceRecord(
                    task_type=f"continuous_{mode}",
                    goal=sub_goal,
                    provider=provider,
                    model=model_name or "",
                    ok=cycle_ok,
                    score=1.0 if cycle_ok else 0.0,
                    duration_ms=int(cycle_out.get("duration_ms", 0)),
                    failure_stage="" if cycle_ok else str(cycle_out.get("failed_stage") or "cycle"),
                    failure_reason="" if cycle_ok else str(cycle_out.get("failure_reason") or ""),
                    lesson=(
                        f"تعلم مستمر ({mode}) نجح وأضاف {extracted_funcs} للهدف '{base_goal[:55]}'."
                        if cycle_ok
                        else ""
                    ),
                )
            )

            record = {
                "cycle": idx,
                "goal": sub_goal,
                "ok": cycle_ok,
                "functions": extracted_funcs,
                "web_hits": web_info.get("hits_count", 0),
                "web_summary": web_info.get("notes", "")[:240],
                "dialogue_summary": dialogue_info.get("dialogue_summary", "")[:240],
                "committed": bool((cycle_out.get("github") or {}).get("committed")),
                "commit_sha": (cycle_out.get("github") or {}).get("commit_sha", ""),
                "failed_stage": cycle_out.get("failed_stage"),
                "failure_reason": cycle_out.get("failure_reason"),
            }
            cycle_results.append(record)

            try:
                self.orchestrator.memory.store_memory(
                    category="continuous_learning_cycle",
                    content=json.dumps(record, ensure_ascii=False),
                    sync_github=False,
                )
            except Exception:
                pass

        if auto_commit and any(r.get("ok") for r in cycle_results):
            try:
                mem_state = self.orchestrator.memory.load(prefer_remote=False)
                self.orchestrator.memory.save(mem_state, sync_github=True)
            except Exception:
                pass

        succeeded = sum(1 for r in cycle_results if r.get("ok"))
        return {
            "ok": succeeded > 0,
            "command": parsed,
            "spawned_agent": spawned_agent_name,
            "cycles_executed": len(cycle_results),
            "cycles_succeeded": succeeded,
            "total_duration_ms": int((time.time() - batch_start) * 1000),
            "learned_lessons_count": len(self.orchestrator.learning_engine.learned_lessons),
            "cycles": cycle_results,
        }


def add_continuous_learning_method_to_orchestrator() -> None:
    """ربط دالة run_command مباشرة بكلاس GeoLinkOrchestrator إن لم تكن موجودة."""
    if not hasattr(GeoLinkOrchestrator, "run_command"):
        def _run_command(self: GeoLinkOrchestrator, command_text: str, **kwargs: Any) -> dict[str, Any]:
            learner = ContinuousWebToolLearner(orchestrator=self)
            return learner.execute_command(command_text, **kwargs)

        setattr(GeoLinkOrchestrator, "run_command", _run_command)


add_continuous_learning_method_to_orchestrator()
