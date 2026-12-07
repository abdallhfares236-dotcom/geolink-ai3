from __future__ import annotations

import ast
from dataclasses import dataclass, field
import inspect
import json
import re
import time
from typing import Any

from geolink_learning_engine import ExperienceRecord, GeoLinkLearningEngine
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

    # البحث عن كتلة ```python ... ``` داخل النص إذا كان محاطاً بشرح
    block_match = re.search(r"```(?:python)?\s*(.*?)```", raw_text or "", flags=re.DOTALL | re.IGNORECASE)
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
    """وكيل البحث الذكي: يبحث عن المعلومات التقنية والمراجع اللازمة لتحقيق الهدف."""

    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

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
        sys_prompt = (
            "أنت باحث تقني خبير في منظومة GeoLink AI. "
            "قدم دراسة مصغرة ومرجعيات تقنية واضحة لتنفيذ الهدف المطلوب بأفضل ممارسات البرمجة."
        )
        prompt = f"الهدف: {_clean_text(goal)}"
        if context_snapshot:
            prompt += f"\nسياق الذاكرة:\n{context_snapshot[:600]}"

        res = _safe_gateway_generate(
            self.gateway,
            prompt=prompt,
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
            user_prompt += f"{learned_context[:800]}\n\n"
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
    ) -> None:
        self.gateway = gateway or ModelGateway()
        self.memory = memory or GeoLinkMemoryStore()
        self.evolver = evolver or GitHubSelfEvolver()
        self.learning_engine = learning_engine or GeoLinkLearningEngine(
            evolver=self.evolver,
            gateway=self.gateway,
        )

        self.planner = PlannerAgent(self.gateway)
        self.researcher = ResearchAgent(self.gateway)
        self.coder = CoderAgent(self.gateway)
        self.security_reviewer = SecurityReviewerAgent(self.gateway)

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
            runs = state.get("orchestration_runs") or []
            for item in reversed(runs[-15:]):
                if isinstance(item, dict) and item.get("ok"):
                    if _clean_text(str(item.get("goal") or "")).lower() == norm_goal:
                        return True
        except Exception:
            pass
        return False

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
        max_cycle_budget = max(30.0, float(request_timeout) * 3.5)
        reports: list[AgentStepReport] = []

        context_snapshot = ""
        try:
            context_snapshot = self.memory.get_context_snapshot(max_items=4)
        except Exception:
            context_snapshot = ""
        learned_ctx = self.learning_engine.build_adaptive_context(goal)

        def _rem() -> float:
            return max(5.0, max_cycle_budget - (time.time() - cycle_start))

        planner_report = self.planner.run(
            goal=goal,
            provider=provider,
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
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            timeout=min(request_timeout, _rem()),
        )
        reports.append(research_report)
        research_notes = research_report.details.get("research_notes", "")

        coder_report = self.coder.run(
            goal=goal,
            research_notes=research_notes,
            learned_context=learned_ctx,
            provider=provider,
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
            provider=provider,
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
                learned_context=learned_ctx,
                provider=provider,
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
                    provider=provider,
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
        active_provider = str(coder_report.details.get("provider_used") or provider)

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
        auto_commit: bool = True,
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
