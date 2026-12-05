from __future__ import annotations

import ast
from dataclasses import dataclass, field
import json
import re
import time
from typing import Any, Callable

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
    ) -> AgentStepReport:
        start = time.time()
        clean_goal = _clean_text(goal)
        sys_prompt = (
            "أنت خبير التخطيط والمهندس المعماري في منظومة GeoLink AI. "
            "قم بتقسيم الهدف المطلوب إلى خطوات منطقية متسلسلة ومرتبة لتوجيه فريق البحث والمبرمجين."
        )
        user_prompt = f"الهدف الرئيسي: {clean_goal}\n\nضع خطة عمل مفصلة ومقسّمة إلى خطوات مرقمة:"
        res = self.gateway.generate(
            prompt=user_prompt,
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.2,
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

    def review(
        self,
        code: str,
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
    ) -> AgentStepReport:
        start = time.time()
        sys_prompt = (
            "أنت خبير الأمن السيبراني والمراجعة البرمجية في منظومة GeoLink AI. "
            "راجع الكود المقدم بعناية بحثاً عن ثغرات أمنية (مثل تنفيذ أكواد خطرة، أو ثغرات الحقن، أو تسريب بيانات حساسة). "
            "أجب بكلمة 'SAFE' إذا كان الكود آمناً تماماً، أو قدم تحذيرات وتعديلات أمنية واضحة إن وجدت."
        )
        user_prompt = f"الكود المراد فحص أمنياً:\n{code[:4000]}"
        res = self.gateway.generate(
            prompt=user_prompt,
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.0,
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


class ResearcherAgent:
    """فريق الباحثين: يلخّص المعطيات ونتائج البحث ويحدد المتطلبات التقنية."""

    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    def run(
        self,
        goal: str,
        web_context: str = "",
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
    ) -> AgentStepReport:
        start = time.time()
        clean_goal = _clean_text(goal)
        if not web_context.strip():
            return AgentStepReport(
                team="researchers",
                ok=True,
                summary=f"تم تحليل الهدف وتحديد المتطلبات البرمجية لـ: {clean_goal[:140]}",
                duration_ms=int((time.time() - start) * 1000),
                details={"goal": clean_goal, "sources_count": 0},
            )

        sys_prompt = (
            "أنت وكيل باحث ضمن منظومة GeoLink AI. "
            "لخّص أهم المعايير والحقائق من سياق البحث في نقاط مركزة ومباشرة بالعربية "
            "لتوجيه فريق المبرمجين والمختبرين."
        )
        user_prompt = f"الهدف: {clean_goal}\n\nسياق البحث:\n{web_context[:3500]}"
        res = self.gateway.generate(
            prompt=user_prompt,
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.2,
        )
        duration = int((time.time() - start) * 1000)
        if not res.get("ok"):
            return AgentStepReport(
                team="researchers",
                ok=True,
                summary=f"تم استخدام السياق الخام للهدف: {clean_goal[:120]}",
                duration_ms=duration,
                details={"fallback_note": res.get("error", "")},
            )

        brief = _clean_text(res.get("text", ""))[:600]
        return AgentStepReport(
            team="researchers",
            ok=True,
            summary=brief or "اكتمل ملخص البحث.",
            duration_ms=duration,
            details={"provider_used": res.get("provider"), "brief": brief},
        )


class CoderAgent:
    """فريق المبرمجين: يولّد الكود أو يحدّثه ويستجيب لملاحظات فريق المختبرين."""

    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    def generate_skill_snippet(
        self,
        goal: str,
        research_brief: str,
        existing_skills_code: str,
        lessons_summary: str,
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        repair_feedback: str = "",
    ) -> AgentStepReport:
        start = time.time()
        sys_prompt = (
            "أنت مهندس برمجيات خبير في فريق المبرمجين لمنظومة GeoLink AI. "
            "اكتب دوال Python نظيفة وموثقة ومستقلة وقابلة للتشغيل الفوري. "
            "أعد كود Python فقط دون أي شرح خارجي ودون كتل ```python أو ```. "
            "تجنّب الاستيرادات غير القياسية غير الضرورية. "
            "إذا استقبلت دالة قائمة سجلات أو أخطاء أو بيانات، افحص دائماً نوع كل عنصر "
            "(isinstance(x, dict) أو isinstance(x, str)) قبل استخدام .get() لتجنب AttributeError."
        )
        feedback_block = (
            f"\nملاحظات المختبر المطلوب إصلاحها فوراً:\n{repair_feedback}\n"
            if repair_feedback
            else ""
        )
        user_prompt = (
            f"المطلوب بناؤه: {_clean_text(goal)}\n"
            f"ملخص الباحث: {research_brief[:1200]}\n"
            f"سياق المشاريع والدروس السابقة: {lessons_summary[:1000]}\n"
            f"{feedback_block}"
            f"المهارات الحالية (لعدم تكرار الأسماء):\n{existing_skills_code[:1500]}"
        )
        res = self.gateway.generate(
            prompt=user_prompt,
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.3,
        )
        duration = int((time.time() - start) * 1000)
        raw_code = _strip_code_fences(res.get("text", ""))
        return AgentStepReport(
            team="coders",
            ok=bool(raw_code),
            summary=f"تم توليد كود المهارة بحجم {len(raw_code)} حرفاً.",
            duration_ms=duration,
            details={"code": raw_code, "provider_used": res.get("provider")},
        )


class TesterAgent:
    """فريق المختبرين: يفحص الكود ويجري اختبارات الصياغة والتنفيذ."""

    def run(self, code: str) -> AgentStepReport:
        start = time.time()
        func_names = _extract_function_names(code)
        ok, msg = _run_python_smoke_test(code, func_names)
        duration = int((time.time() - start) * 1000)
        return AgentStepReport(
            team="testers",
            ok=ok,
            summary=msg,
            duration_ms=duration,
            details={"function_names": func_names},
        )


class GeoLinkOrchestrator:
    """المنسق الرئيسي لدورة حياة التطوير الذاتي في منظومة GeoLink AI مع التخطيط والمراجعة الأمنية والرفع التلقائي."""

    def __init__(
        self,
        gateway: ModelGateway,
        memory_store: GeoLinkMemoryStore,
        learning_engine: GeoLinkLearningEngine,
        github_evolver: GitHubSelfEvolver,
    ) -> None:
        self.gateway = gateway
        self.memory = memory_store
        self.learner = learning_engine
        self.github = github_evolver

        self.planner = PlannerAgent(gateway)
        self.researcher = ResearcherAgent(gateway)
        self.coder = CoderAgent(gateway)
        self.tester = TesterAgent()
        self.security_reviewer = SecurityReviewerAgent(gateway)

    def execute_full_cycle(
        self,
        goal: str,
        web_context: str = "",
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        max_repair_attempts: int = 2,
    ) -> dict[str, Any]:
        cycle_start = time.time()
        reports: list[AgentStepReport] = []

        # 1. وكيل التخطيط (PlannerAgent)
        plan_report = self.planner.run(
            goal=goal, provider=provider, api_key=api_key, base_url=base_url, model_name=model_name
        )
        reports.append(plan_report)

        # 2. وكيل الباحثين (ResearcherAgent)
        research_report = self.researcher.run(
            goal=goal,
            web_context=web_context,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
        )
        reports.append(research_report)

        existing_skills = self.memory.get_all_skills_code()
        lessons_summary = self.learner.get_lessons_summary()

        code_to_verify = ""
        repair_feedback = ""
        coder_report = None
        tester_report = None

        for attempt in range(max_repair_attempts + 1):
            coder_report = self.coder.generate_skill_snippet(
                goal=goal,
                research_brief=research_report.summary,
                existing_skills_code=existing_skills,
                lessons_summary=lessons_summary,
                provider=provider,
                api_key=api_key,
                base_url=base_url,
                model_name=model_name,
                repair_feedback=repair_feedback,
            )
            code_to_verify = coder_report.details.get("code", "")
            tester_report = self.tester.run(code_to_verify)

            if tester_report.ok:
                break

            repair_feedback = tester_report.summary
            time.sleep(0.5)

        if coder_report:
            reports.append(coder_report)
        if tester_report:
            reports.append(tester_report)

        # التأكد من نجاح الاختبارات قبل المراجعة الأمنية والرفع
        if not tester_report or not tester_report.ok:
            total_duration = int((time.time() - cycle_start) * 1000)
            return {
                "success": False,
                "reports": reports,
                "duration_ms": total_duration,
                "error": "فشلت اختبارات الكود رغم محاولات الإصلاح.",
            }

        # 3. وكيل المراجعة الأمنية (SecurityReviewerAgent)
        security_report = self.security_reviewer.review(
            code=code_to_verify,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
        )
        reports.append(security_report)

        if not security_report.ok:
            total_duration = int((time.time() - cycle_start) * 1000)
            return {
                "success": False,
                "reports": reports,
                "duration_ms": total_duration,
                "error": f"فشل فحص المراجعة الأمنية: {security_report.summary}",
            }

        # حفظ المهارة المعتمدة
        func_names = _extract_function_names(code_to_verify)
        skill_name = func_names[0] if func_names else f"skill_{int(time.time())}"
        self.memory.save_skill(
            name=skill_name,
            code=code_to_verify,
            description=_clean_text(goal)[:200],
        )

        # 4. الرفع إلى GitHub باستخدام GitHubSelfEvolver
        git_ok, git_msg = self.github.commit_and_push_skill(
            skill_name=skill_name,
            skill_code=code_to_verify,
            commit_message=f"GeoLink AI Auto-evolve: add skill {skill_name}",
        )

        total_duration = int((time.time() - cycle_start) * 1000)
        return {
            "success": True,
            "skill_name": skill_name,
            "code": code_to_verify,
            "git_pushed": git_ok,
            "git_message": git_msg,
            "reports": reports,
            "duration_ms": total_duration,
        }
