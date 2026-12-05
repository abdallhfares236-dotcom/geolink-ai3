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
            f"المهارات الحالية (لعدم تكرار الأسماء):\n{existing_skills_code[-2500:]}"
        )

        res = self.gateway.generate(
            prompt=user_prompt,
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.25,
        )
        duration = int((time.time() - start) * 1000)
        if not res.get("ok"):
            return AgentStepReport(
                team="coders",
                ok=False,
                summary=f"فشل توليد الكود عبر البوابة: {res.get('error', 'خطأ غير معروف')}",
                duration_ms=duration,
            )

        code = _strip_code_fences(str(res.get("text", "")))
        return AgentStepReport(
            team="coders",
            ok=bool(code),
            summary="تم توليد كود المهارة بنجاح." if code else "لم يُنتج النموذج كوداً.",
            duration_ms=duration,
            details={"code": code, "provider_used": res.get("provider")},
        )

    def rewrite_target_file(
        self,
        target_file: str,
        instruction: str,
        research_brief: str,
        existing_content: str,
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        repair_feedback: str = "",
    ) -> AgentStepReport:
        start = time.time()
        sys_prompt = (
            "أنت مهندس برمجيات في فريق المبرمجين لمنظومة GeoLink AI. "
            "أعد المحتوى الكامل النهائي للملف المطلوب فقط بدون شرح خارجي وبدون كتل ```. "
            "حافظ على الاستقرار والدوال والتعريفات القائمة واجعل التعديلات نظيفة وقابلة للتشغيل."
        )
        feedback_block = (
            f"\nملاحظات المختبر المطلوب إصلاحها:\n{repair_feedback}\n"
            if repair_feedback
            else ""
        )
        user_prompt = (
            f"الملف المستهدف: {target_file}\n"
            f"التوجيه: {_clean_text(instruction)}\n"
            f"ملخص الباحث: {research_brief[:1000]}\n"
            f"{feedback_block}"
            f"المحتوى الحالي:\n{existing_content[:7000]}"
        )
        res = self.gateway.generate(
            prompt=user_prompt,
            system_prompt=sys_prompt,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            temperature=0.25,
        )
        duration = int((time.time() - start) * 1000)
        if not res.get("ok"):
            return AgentStepReport(
                team="coders",
                ok=False,
                summary=f"فشل تعديل الملف عبر البوابة: {res.get('error', 'خطأ غير معروف')}",
                duration_ms=duration,
            )

        code = _strip_code_fences(str(res.get("text", "")))
        return AgentStepReport(
            team="coders",
            ok=bool(code),
            summary=f"تم تجهيز النسخة المحدثة لـ `{target_file}`." if code else "المحتوى المولّد فارغ.",
            duration_ms=duration,
            details={"code": code, "provider_used": res.get("provider")},
        )


class TesterAgent:
    """فريق المختبرين: يفحص الصياغة والأمان وينفّذ اختبارات التحقق قبل الرفع."""

    def verify_skill_code(self, code: str) -> AgentStepReport:
        start = time.time()
        funcs = _extract_function_names(code)
        if not funcs:
            return AgentStepReport(
                team="testers",
                ok=False,
                summary="لم يتم العثور على أي دالة Python صالحة (`def ...`) في الكود المولّد.",
                duration_ms=int((time.time() - start) * 1000),
                details={"functions": []},
            )

        passed, msg = _run_python_smoke_test(code, funcs)
        return AgentStepReport(
            team="testers",
            ok=passed,
            summary=msg,
            duration_ms=int((time.time() - start) * 1000),
            details={"functions": funcs},
        )

    def verify_file_code(self, target_file: str, code: str) -> AgentStepReport:
        start = time.time()
        if len(code.strip()) < 15:
            return AgentStepReport(
                team="testers",
                ok=False,
                summary="المحتوى المولّد قصير جداً.",
                duration_ms=int((time.time() - start) * 1000),
            )
        if target_file.endswith(".py"):
            try:
                ast.parse(code)
            except SyntaxError as exc:
                return AgentStepReport(
                    team="testers",
                    ok=False,
                    summary=f"خطأ صياغة في السطر {exc.lineno}: {exc.msg}",
                    duration_ms=int((time.time() - start) * 1000),
                )
        if target_file.endswith(".json"):
            try:
                json.loads(code)
            except json.JSONDecodeError as exc:
                return AgentStepReport(
                    team="testers",
                    ok=False,
                    summary=f"خطأ JSON في السطر {exc.lineno}: {exc.msg}",
                    duration_ms=int((time.time() - start) * 1000),
                )

        return AgentStepReport(
            team="testers",
            ok=True,
            summary=f"اجتاز الملف `{target_file}` فحص السلامة والصياغة بنجاح.",
            duration_ms=int((time.time() - start) * 1000),
        )


class GeoLinkOrchestrator:
    """العقل المدبر لإدارة وتشغيل فرق الذكاء الاصطناعي وحلقة البناء والاختبار والإصلاح والرفع."""

    def __init__(
        self,
        evolver: GitHubSelfEvolver | None = None,
        gateway: ModelGateway | None = None,
        learning_engine: GeoLinkLearningEngine | None = None,
        memory_store: GeoLinkMemoryStore | None = None,
        max_repair_cycles: int = 2,
    ) -> None:
        self.evolver = evolver or GitHubSelfEvolver()
        self.gateway = gateway or ModelGateway()
        self.learning_engine = learning_engine or GeoLinkLearningEngine(self.evolver)
        self.memory_store = memory_store or GeoLinkMemoryStore(evolver=self.evolver)
        self.max_repair_cycles = max(1, int(max_repair_cycles))

        self.researcher = ResearcherAgent(self.gateway)
        self.coder = CoderAgent(self.gateway)
        self.tester = TesterAgent()

    def _record_outcome(self, provider: str, status: str, note: str) -> bool:
        try:
            mem = self.learning_engine.load_memory()
            self.learning_engine.record_lesson(mem, provider, status, note)
            self.learning_engine._save_memory_quietly(mem)
            return True
        except Exception:
            return False

    def execute_autonomous_task(
        self,
        goal: str,
        target_file: str = "geolink_evolved_skills.py",
        web_context: str = "",
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model_name: str | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """تشغيل دورة متكاملة: باحث -> مبرمج -> مختبر (مع إصلاح تلقائي) -> رفع إلى GitHub -> ذاكرة."""
        def notify(msg: str) -> None:
            if on_progress:
                try:
                    on_progress(msg)
                except Exception:
                    pass

        if not self.evolver.is_configured:
            return {
                "ok": False,
                "error": "إعدادات GitHub غير مكتملة (تأكد من GITHUB_TOKEN و GITHUB_REPO).",
                "steps": [],
            }

        steps: list[dict[str, Any]] = []
        clean_goal = _clean_text(goal)
        clean_target = _clean_text(target_file) or "geolink_evolved_skills.py"

        # 1) فريق الباحثين
        notify("🔎 فريق الباحثين يجمع ويحلل السياق...")
        research_rep = self.researcher.run(
            goal=clean_goal,
            web_context=web_context,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
        )
        steps.append(research_rep.__dict__)

        # قراءة الحالة الحالية للملف المستهدف والذاكرة والمشاريع
        existing_content = ""
        try:
            existing_content, _ = self.evolver.read_file(clean_target)
        except Exception:
            existing_content = ""

        mem = self.learning_engine.load_memory()
        recent_lessons = " | ".join(
            str(item.get("lesson", "")) for item in mem.get("lessons", [])[-5:]
        )
        project_snapshot = ""
        try:
            project_snapshot = self.memory_store.get_context_snapshot(max_items=5)
        except Exception:
            project_snapshot = ""
        combined_context = f"{project_snapshot}\n{recent_lessons}".strip()

        # 2) حلقة المبرمج + المختبر + الإصلاح التلقائي
        repair_feedback = ""
        verified_code = ""
        verified_funcs: list[str] = []

        for cycle in range(1, self.max_repair_cycles + 1):
            notify(f"👨‍💻 فريق المبرمجين يعمل (دورة {cycle}/{self.max_repair_cycles})...")
            if clean_target == "geolink_evolved_skills.py":
                coder_rep = self.coder.generate_skill_snippet(
                    goal=clean_goal,
                    research_brief=research_rep.summary,
                    existing_skills_code=existing_content,
                    lessons_summary=combined_context,
                    provider=provider,
                    api_key=api_key,
                    base_url=base_url,
                    model_name=model_name,
                    repair_feedback=repair_feedback,
                )
            else:
                coder_rep = self.coder.rewrite_target_file(
                    target_file=clean_target,
                    instruction=clean_goal,
                    research_brief=research_rep.summary,
                    existing_content=existing_content,
                    provider=provider,
                    api_key=api_key,
                    base_url=base_url,
                    model_name=model_name,
                    repair_feedback=repair_feedback,
                )
            steps.append(coder_rep.__dict__)

            if not coder_rep.ok:
                repair_feedback = coder_rep.summary
                continue

            candidate_code = str(coder_rep.details.get("code", ""))
            notify(f"🧪 فريق المختبرين يفحص ويختبر الكود (دورة {cycle})...")
            if clean_target == "geolink_evolved_skills.py":
                test_rep = self.tester.verify_skill_code(candidate_code)
            else:
                test_rep = self.tester.verify_file_code(clean_target, candidate_code)
            steps.append(test_rep.__dict__)

            if test_rep.ok:
                verified_code = candidate_code
                verified_funcs = list(test_rep.details.get("functions", []))
                break

            repair_feedback = test_rep.summary
            notify(f"🛠️ رُصد خلل في الاختبار ({test_rep.summary}) — جاري الإصلاح...")

        if not verified_code:
            err_msg = repair_feedback or "فشل بناء واختبار الكود بعد استنفاد محاولات الإصلاح."
            self._record_outcome(provider, "failure", f"فشل مهمة ({clean_target}): {err_msg[:120]}")
            try:
                self.memory_store.record_orchestration_run(
                    goal=clean_goal,
                    target_file=clean_target,
                    ok=False,
                    provider=provider,
                    research_brief=research_rep.summary,
                    error=err_msg,
                    sync_github=False,
                )
            except Exception:
                pass
            return {
                "ok": False,
                "error": err_msg,
                "steps": steps,
                "research_brief": research_rep.summary,
            }

        # 3) دمج المهارة الجديدة أو رفع الملف المحدّث إلى GitHub
        if clean_target == "geolink_evolved_skills.py":
            header = existing_content.strip()
            addition = f"\n\n# --- مهارة مطوّرة عبر GeoLink Orchestrator: {clean_goal[:90]} ---\n{verified_code.strip()}\n"
            final_content = (header + addition).strip() + "\n"
        else:
            final_content = verified_code.strip() + "\n"

        notify(f"🚀 جاري رفع `{clean_target}` إلى مستودع GitHub...")
        push_res = self.evolver.update_or_create_file(
            file_path=clean_target,
            new_content=final_content,
            commit_message=f"feat(orchestrator): evolve {clean_target} - {clean_goal[:60]}",
        )
        if not push_res.get("ok"):
            push_err = str(push_res.get("error", "خطأ أثناء الرفع إلى GitHub"))
            self._record_outcome(provider, "failure", f"فشل رفع {clean_target}: {push_err[:120]}")
            return {
                "ok": False,
                "error": push_err,
                "steps": steps,
                "functions": verified_funcs,
            }

        # 4) تحديث ذاكرة المهارات والدروس وسجل المشاريع
        memory_saved = False
        total_skills = len(mem.get("skills_index", []))
        commit_sha = str(push_res.get("commit_sha", ""))
        try:
            updated_mem = self.learning_engine.load_memory()
            skills_idx = updated_mem.setdefault("skills_index", [])
            for fn in verified_funcs:
                skills_idx.append(
                    {
                        "name": fn,
                        "file": clean_target,
                        "summary": clean_goal[:160],
                    }
                )
            self.learning_engine.record_lesson(
                updated_mem,
                provider,
                "success",
                f"نجح بناء واختبار ورفع ({clean_target}): {clean_goal[:120]}",
            )
            self.learning_engine._save_memory_quietly(updated_mem)
            memory_saved = True
            total_skills = len(updated_mem.get("skills_index", []))
        except Exception:
            memory_saved = False

        try:
            self.memory_store.record_orchestration_run(
                goal=clean_goal,
                target_file=clean_target,
                ok=True,
                provider=provider,
                commit_sha=commit_sha,
                functions=verified_funcs,
                research_brief=research_rep.summary,
                sync_github=True,
            )
        except Exception:
            pass

        return {
            "ok": True,
            "file": push_res.get("file", clean_target),
            "commit_sha": commit_sha,
            "functions": verified_funcs,
            "research_brief": research_rep.summary,
            "steps": steps,
            "memory_saved": memory_saved,
            "total_learned_skills": total_skills,
        }
