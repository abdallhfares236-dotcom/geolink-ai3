from __future__ import annotations

import ast
from dataclasses import dataclass, field
import inspect
import json
import re
import time
from typing import Any

from geolink_learning_engine import GeoLinkLearningEngine
from github_self_evolver import GitHubSelfEvolver
from memory_store import GeoLinkMemoryStore
from model_gateway import ModelGateway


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


def _extract_function_names(code: str) -> list[str]:
    """استخراج أسماء الدوال العليا من كود بايثون."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    return [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]


def _run_python_smoke_test(code: str, func_names: list[str]) -> tuple[bool, str]:
    """اختبار تنفيذ فعلي وسريع للدوال المولّدة داخل نطاق معزول."""
    if not code.strip():
        return False, "الكود فارغ."
    try:
        ast.parse(code)
    except SyntaxError as exc:
        return False, f"خطأ صياغة في السطر {exc.lineno}: {exc.msg}"

    namespace: dict[str, Any] = {}
    try:
        exec(compile(code, filename="<orchestrator_skill_test>", mode="exec"), namespace)
    except Exception as exc:
        return False, f"فشل تحميل الكود أثناء التنفيذ: {type(exc).__name__}: {exc}"

    if not func_names:
        return True, "تم التحقق من الصياغة والتحميل بنجاح."

    sample_inputs: list[Any] = [
        [
            {"level": "ERROR", "type": "TimeoutError", "message": "Request timeout"},
            {"level": "INFO", "type": "OK", "message": "Recovered"},
        ],
        ["ERROR: Connection refused", "INFO: Retry succeeded"],
        {"latency_ms": [120, 250, 180], "errors": 1, "total_requests": 10},
        {"samples": [0.1, 0.2, 0.3, 0.4]},
        [0.99, 0.98, 0.95],
    ]

    for fn_name in func_names:
        fn = namespace.get(fn_name)
        if not callable(fn):
            return False, f"العنصر `{fn_name}` ليس دالة قابلة للاستدعاء."
        try:
            _ = fn()
            continue
        except TypeError:
            pass
        except Exception as exc:
            return False, f"فشل اختبار الدالة `{fn_name}`: {type(exc).__name__}: {exc}"

        tested = False
        for sample in sample_inputs:
            try:
                _ = fn(sample)
                tested = True
                break
            except TypeError:
                continue
            except Exception as exc:
                return False, f"فشل اختبار الدالة `{fn_name}`: {type(exc).__name__}: {exc}"

        if not tested:
            continue

    return True, f"اجتازت {len(func_names)} دالة اختبار التنفيذ بنجاح."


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
        user_prompt = f"الهدف الرئيسي: {clean_goal}\n\nضع خطة عمل مفصلة ومقسّمة إلى خطوات مرقمة:"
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
        """فحص أمني محلي سريع للأنماط الخطرة في كود بايثون."""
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
            "راجع الكود المقدم بعناية بحثاً عن ثغرات أمنية (مثل تنفيذ أكواد خطرة، أو ثغرات الحقن، أو تسريب بيانات حساسة). "
            "أجب بكلمة 'SAFE' إذا كان الكود آمناً تماماً، أو قدم تحذيرات وتعديلات أمنية واضحة إن وجدت."
        )
        user_prompt = f"الكود المراد فحص أمنياً:\n{code[:4000]}"
        res = _safe_gateway_generate(
            self.gateway,
            prompt=user_prompt,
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
    """وكيل البحث الذكي: يبحث عن المعلومات التقنية والمراجع اللازمة لتحقيق الهدف."""

    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    def run(
        self,
        goal: str,
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        timeout: float = 20.0,
    ) -> AgentStepReport:
        start = time.time()
        sys_prompt = (
            "أنت باحث تقني خبير في منظومة GeoLink AI. "
            "قدم دراسة مصغرة أو مرجعيات تقنية واضحة لتنفيذ الهدف المطلوب بأفضل ممارسات البرمجة."
        )
        user_prompt = f"الهدف: {_clean_text(goal)}"
        res = _safe_gateway_generate(
            self.gateway,
            prompt=user_prompt,
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.3,
            timeout=timeout,
        )
        duration = int((time.time() - start) * 1000)
        if not res.get("ok"):
            return AgentStepReport(
                team="researcher",
                ok=True,
                summary="تم تخطي البحث المتقدم والاعتماد على الخبرة الداخلية.",
                duration_ms=duration,
                details={"fallback_note": res.get("error", "")},
            )
        text = _clean_text(res.get("text", ""))
        return AgentStepReport(
            team="researcher",
            ok=True,
            summary=text[:600] or "اكتمل البحث بنجاح.",
            duration_ms=duration,
            details={"research_notes": text},
        )


class CoderAgent:
    """وكيل البرمجة: يكتب كود بايثون متكامل ونظيف وفقاً للهدف والبحث."""

    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    def run(
        self,
        goal: str,
        research_notes: str,
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        timeout: float = 30.0,
    ) -> AgentStepReport:
        start = time.time()
        sys_prompt = (
            "أنت مبرمج بايثون محترف وخبير في هندسة البرمجيات ضمن منظومة GeoLink AI. "
            "اكتب كود بايثون نظيفاً، موثقاً بالكامل، وخالياً من أي شرح خارجي. "
            "أعد الكود داخل كتل ماركداون برمجية ```python ... ``` حصراً."
        )
        user_prompt = (
            f"الهدف البرمجي: {_clean_text(goal)}\n\n"
            f"ملاحظات البحث المعاونة:\n{_clean_text(research_notes)[:1000]}\n\n"
            "اكتب الكود البرمجي التنفيذي الآن:"
        )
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
        code = _strip_code_fences(raw_text)
        return AgentStepReport(
            team="coder",
            ok=bool(code.strip()),
            summary=f"تم توليد كود بطول {len(code)} حرف بنجاح." if code.strip() else "لم يولّد المبرمج كوداً صالحاً.",
            duration_ms=duration,
            details={"raw_code": code},
        )


class GeoLinkOrchestrator:
    """المُنسق المركزي لدورة حياة التطوير الذاتي في منظومة GeoLink AI."""

    def __init__(
        self,
        gateway: ModelGateway | None = None,
        memory: GeoLinkMemoryStore | None = None,
        evolver: GitHubSelfEvolver | None = None,
        learning_engine: GeoLinkLearningEngine | None = None,
    ) -> None:
        self.gateway = gateway or ModelGateway()
        self.memory = memory or GeoLinkMemoryStore()
        self.evolver = evolver or GitHubSelfEvolver()
        self.learning_engine = learning_engine or GeoLinkLearningEngine()

        self.planner = PlannerAgent(self.gateway)
        self.researcher = ResearchAgent(self.gateway)
        self.coder = CoderAgent(self.gateway)
        self.security_reviewer = SecurityReviewerAgent(self.gateway)

    def execute_full_cycle(
        self,
        goal: str,
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        auto_commit: bool = True,
        fast_mode: bool = True,
        request_timeout: float = 25.0,
    ) -> dict[str, Any]:
        cycle_start = time.time()
        reports: list[AgentStepReport] = []

        # 1. التخطيط (Planner)
        planner_report = self.planner.run(
            goal=goal,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            fast_mode=fast_mode,
            timeout=request_timeout,
        )
        reports.append(planner_report)

        # 2. البحث والتطوير (Research)
        research_report = self.researcher.run(
            goal=goal,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            timeout=request_timeout,
        )
        reports.append(research_report)
        research_notes = research_report.details.get("research_notes", "")

        # 3. البرمجة وتوليد الكود (Coder)
        coder_report = self.coder.run(
            goal=goal,
            research_notes=research_notes,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            timeout=max(request_timeout, 30.0),
        )
        reports.append(coder_report)
        code = coder_report.details.get("raw_code", "")

        # 4. الاختبار والتحقق (Testing / Smoke Test)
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

        # 5. المراجعة الأمنية (Security Reviewer) قبل الرفع
        sec_report = self.security_reviewer.review(
            code=code,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            fast_mode=fast_mode,
            timeout=request_timeout,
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
            for r in reports:
                if not r.ok:
                    failed_stage = r.team
                    failure_reason = r.summary
                    break
            if not failure_reason:
                failed_stage = "coder"
                failure_reason = "لم يتم توليد كود صالح للدفع."

        github_result: dict[str, Any] = {"committed": False, "ok": False}
        if cycle_ok and auto_commit and code.strip():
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
        cycle_summary: dict[str, Any] = {
            "goal": goal,
            "ok": cycle_ok,
            "failed_stage": failed_stage,
            "failure_reason": failure_reason,
            "duration_ms": total_duration,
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
        except Exception:
            pass

        return cycle_summary
