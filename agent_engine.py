import inspect
from typing import Any, Callable, Dict, List, Optional, Tuple
from google.genai import types

from model_gateway import GeminiGateway
from skill_registry import AGENT_ROLES, SkillRegistry


class GeoLinkAgentEngine:
    """
    محرك الوكلاء لـ GeoLink AI: يدمج الأدوات الأساسية ومهارات SkillRegistry حسب الدور،
    ويدعم الاستدعاء متعدد الدورات والتفويض وتنسيق سير عمل الفريق.
    """

    ROLE_INSTRUCTIONS: Dict[str, str] = {
        "general": (
            "أنت الوكيل العام والمنسّق في GeoLink AI. نسّق الحلول، استخدم الأدوات المتاحة "
            "عند الحاجة للبيانات الحية أو الحسابات، وقدّم إجابة منظمة ومباشرة."
        ),
        "coder": (
            "أنت الوكيل المتخصص في البرمجة والهندسة في GeoLink AI. ركّز على كتابة كود نظيف "
            "وقابل للصيانة مع التحقق من المدخلات والحالات الحدية واستخدام الأدوات الحسابية والملفات."
        ),
        "researcher": (
            "أنت الوكيل المتخصص في البحث والتحليل في GeoLink AI. استخرج الحقائق من البيانات "
            "والملفات وقواعد البيانات عبر الأدوات، وحلل الاتجاهات والمخاطر بدقة وموضوعية."
        ),
        "ui_builder": (
            "أنت الوكيل المتخصص في تصميم الواجهات والمواقع في GeoLink AI. صمّم واجهات واضحة "
            "وسهلة الاستخدام تعرض النتائج والتنبيهات والمخططات أو الحقول بترتيب منطقي."
        ),
        "tester": (
            "أنت الوكيل المتخصص في الاختبار وضمان الجودة في GeoLink AI. افحص الفرضيات، "
            "واختبر الحالات الحدية والأخطاء المحتملة، وحدد خطوات التحقق لضمان موثوقية الحل."
        ),
    }

    def __init__(
        self,
        gateway: GeminiGateway,
        tools: Optional[List[Callable[..., Any]]] = None,
        skill_registry: Optional[SkillRegistry] = None,
        max_turns: int = 8,
    ):
        self.gateway = gateway
        self.base_tools: List[Callable[..., Any]] = list(tools or [])
        self.skill_registry = skill_registry
        self.max_turns = max(1, int(max_turns or 8))

    @staticmethod
    def _normalize_role(role: Optional[str]) -> str:
        clean = (role or "general").strip().lower()
        return clean if clean in AGENT_ROLES else "general"

    def _tools_for_role(self, role: str) -> Tuple[List[Callable[..., Any]], Dict[str, Callable[..., Any]]]:
        """يجمع الأدوات الأساسية مع المهارات المعتمدة للدور ويعيد القائمة وخريطة الأسماء."""
        tool_map: Dict[str, Callable[..., Any]] = {}
        ordered_tools: List[Callable[..., Any]] = []

        for fn in self.base_tools:
            if callable(fn) and getattr(fn, "__name__", None):
                tool_map[fn.__name__] = fn
                ordered_tools.append(fn)

        if self.skill_registry is not None:
            for skill_fn in self.skill_registry.get_callable_skills_for_role(role):
                name = getattr(skill_fn, "__name__", None)
                if callable(skill_fn) and name and name not in tool_map:
                    tool_map[name] = skill_fn
                    ordered_tools.append(skill_fn)

        return ordered_tools, tool_map

    @staticmethod
    def _extract_function_calls(response: Any) -> List[Any]:
        calls: List[Any] = []
        direct_calls = getattr(response, "function_calls", None)
        if direct_calls:
            calls.extend(direct_calls)
            return calls

        candidates = getattr(response, "candidates", None) or []
        for cand in candidates:
            content = getattr(cand, "content", None)
            parts = getattr(content, "parts", None) or []
            for part in parts:
                fc = getattr(part, "function_call", None)
                if fc is not None:
                    calls.append(fc)
        return calls

    @staticmethod
    def _extract_text(response: Any) -> str:
        txt = getattr(response, "text", None)
        if isinstance(txt, str) and txt.strip():
            return txt.strip()

        parts_out: List[str] = []
        candidates = getattr(response, "candidates", None) or []
        for cand in candidates:
            content = getattr(cand, "content", None)
            parts = getattr(content, "parts", None) or []
            for part in parts:
                p_txt = getattr(part, "text", None)
                if isinstance(p_txt, str) and p_txt:
                    parts_out.append(p_txt)
        return "\n".join(parts_out).strip()

    @staticmethod
    def _coerce_arg_types(fn: Callable[..., Any], raw_args: Dict[str, Any]) -> Dict[str, Any]:
        """يوائم أنواع الوسائط البسيطة (مثل الأرقام السلسلية) مع توقيع الدالة عند الإمكان."""
        coerced: Dict[str, Any] = dict(raw_args or {})
        try:
            sig = inspect.signature(fn)
        except Exception:
            return coerced

        for param_name, param in sig.parameters.items():
            if param_name not in coerced:
                continue
            val = coerced[param_name]
            ann = param.annotation
            if isinstance(val, str):
                if ann is float:
                    try:
                        coerced[param_name] = float(val)
                    except ValueError:
                        pass
                elif ann is int:
                    try:
                        coerced[param_name] = int(val)
                    except ValueError:
                        pass
        return coerced

    def ask_with_trace(
        self,
        prompt: str,
        mode: str = "متكيف",
        role: str = "general",
        context_note: str = "",
    ) -> Dict[str, Any]:
        """يشغّل حلقة استدعاء الأدوات لوكيل بدور محدد ويعيد الإجابة وسجل التتبع."""
        active_role = self._normalize_role(role)
        role_tools, tool_map = self._tools_for_role(active_role)

        role_prefix = self.ROLE_INSTRUCTIONS.get(active_role, self.ROLE_INSTRUCTIONS["general"])
        effective_mode = mode if mode in self.gateway.MODE_PROFILES else "متكيف"

        composed_prompt = f"[{role_prefix}]\n"
        if context_note:
            composed_prompt += f"[سياق إضافي: {context_note}]\n"
        composed_prompt += f"\n{prompt}"

        contents: List[types.Content] = [
            types.Content(
                role="user",
                parts=[types.Part.from_text(text=composed_prompt)],
            )
        ]

        trace: List[Dict[str, Any]] = []
        final_answer = ""

        for turn in range(1, self.max_turns + 1):
            response = self.gateway.generate_step(
                contents=contents,
                tools=role_tools if role_tools else None,
                mode=effective_mode,
            )

            fn_calls = self._extract_function_calls(response)
            if not fn_calls:
                final_answer = self._extract_text(response)
                break

            # إضافة رد النموذج المحتوي على function_call إلى المحادثة
            model_parts: List[types.Part] = []
            candidates = getattr(response, "candidates", None) or []
            if candidates and getattr(candidates[0], "content", None):
                for part in getattr(candidates[0].content, "parts", None) or []:
                    model_parts.append(part)
            else:
                for fc in fn_calls:
                    model_parts.append(types.Part.from_function_call(name=fc.name, args=dict(fc.args or {})))

            contents.append(types.Content(role="model", parts=model_parts))

            tool_response_parts: List[types.Part] = []
            for fc in fn_calls:
                tool_name = getattr(fc, "name", "")
                raw_args = dict(getattr(fc, "args", None) or {})
                target_fn = tool_map.get(tool_name)

                if target_fn is None:
                    exec_result: Dict[str, Any] = {
                        "ok": False,
                        "error": f"الأداة '{tool_name}' غير متاحة للدور '{active_role}'.",
                    }
                    ok_flag = False
                else:
                    call_args = self._coerce_arg_types(target_fn, raw_args)
                    try:
                        out = target_fn(**call_args)
                        if isinstance(out, dict):
                            exec_result = out
                            ok_flag = out.get("ok", True) is not False
                        else:
                            exec_result = {"ok": True, "result": out}
                            ok_flag = True
                    except Exception as exc:
                        exec_result = {"ok": False, "error": f"خطأ أثناء تنفيذ '{tool_name}': {exc}"}
                        ok_flag = False

                trace.append(
                    {
                        "turn": turn,
                        "role": active_role,
                        "tool": tool_name,
                        "args": raw_args,
                        "result": exec_result,
                        "ok": ok_flag,
                    }
                )

                tool_response_parts.append(
                    types.Part.from_function_response(
                        name=tool_name,
                        response={"output": exec_result},
                    )
                )

            contents.append(types.Content(role="user", parts=tool_response_parts))

        if not final_answer:
            final_answer = "تم تنفيذ الخطوات المتاحة؛ راجع سجل الأدوات للتفاصيل الدقيقة."

        return {
            "answer": final_answer,
            "trace": trace,
            "role": active_role,
            "mode": effective_mode,
        }

    def delegate_to_specialist(
        self,
        specialist_role: str,
        task: str,
        context: str = "",
        mode: str = "متكيف",
    ) -> Dict[str, Any]:
        """يفوّض مهمة فرعية إلى وكيل متخصص بدور محدد ويعيد نتيجته ومسار أدواته."""
        target_role = self._normalize_role(specialist_role)
        prompt = f"المهمة الموكلة إليك ({target_role}):\n{task}"
        return self.ask_with_trace(
            prompt=prompt,
            mode=mode,
            role=target_role,
            context_note=context,
        )

    def run_team_workflow(
        self,
        goal: str,
        roles_order: Optional[List[str]] = None,
        mode: str = "تخطيط ومهام طويلة",
    ) -> Dict[str, Any]:
        """ينفّذ هدفاً عبر سلسلة من الأدوار المتخصصة وينسّق مخرجاتها في تقرير موحد."""
        ordered_roles = [
            self._normalize_role(r)
            for r in (roles_order or ["researcher", "coder", "ui_builder", "tester"])
        ]

        stages: List[Dict[str, Any]] = []
        combined_trace: List[Dict[str, Any]] = []
        accumulated_notes: List[str] = []

        for idx, role_name in enumerate(ordered_roles, start=1):
            prior_summary = "\n\n".join(accumulated_notes[-2:]) if accumulated_notes else "لا توجد مخرجات سابقة بعد."
            stage_prompt = (
                f"الهدف العام للمشروع/المهمة:\n{goal}\n\n"
                f"أنت المرحلة {idx} من {len(ordered_roles)} بدور: {role_name}.\n"
                f"استفد من ملخص المراحل السابقة إن وُجد، وقدّم مساهمتك العملية الخاصة بدورك بوضوح:\n"
                f"{prior_summary}"
            )
            stage_res = self.ask_with_trace(
                prompt=stage_prompt,
                mode=mode,
                role=role_name,
            )
            stage_output = stage_res.get("answer", "")
            stage_trace = stage_res.get("trace", [])

            stages.append(
                {
                    "step": idx,
                    "role": role_name,
                    "output": stage_output,
                    "trace": stage_trace,
                }
            )
            combined_trace.extend(stage_trace)
            accumulated_notes.append(f"[{role_name}]: {stage_output[:1200]}")

        sections: List[str] = [f"### تقرير سير عمل الفريق للهدف:\n{goal}\n"]
        for st in stages:
            sections.append(f"#### المرحلة {st['step']}: `{st['role']}`\n{st['output']}")

        return {
            "answer": "\n\n---\n\n".join(sections),
            "stages": stages,
            "trace": combined_trace,
            "roles_order": ordered_roles,
        }
