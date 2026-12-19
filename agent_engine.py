import inspect
import json
import math
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from agent_protocol import AgentMessage, AgentModelGateway, AgentToolSpec
from governance import GovernanceManager
from skill_registry import AGENT_ROLES, SkillRegistry


class GeoLinkAgentEngine:
    """
    محرك الوكلاء لـ GeoLink AI: يدمج الأدوات الأساسية ومهارات SkillRegistry حسب الدور،
    ويدعم الاستدعاء متعدد الدورات، التفويض، تنسيق فرق الوكلاء،
    والتحقق الذاتي والتقييم والمنطق الرمزي (Neuro-Symbolic Verification).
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

    ROLE_REQUIRED_PERMISSION: Dict[str, str] = {
        "general": "execute_safe",
        "researcher": "read",
        "coder": "propose_change",
        "ui_builder": "propose_change",
        "tester": "verify",
    }

    def __init__(
        self,
        gateway: AgentModelGateway,
        tools: Optional[List[Callable[..., Any]]] = None,
        skill_registry: Optional[SkillRegistry] = None,
        governance: Optional[GovernanceManager] = None,
        tool_execution_engine: Optional[Any] = None,
        tool_actor_id: Optional[str] = None,
        max_turns: int = 8,
        min_quality_score: float = 65.0,
        max_self_corrections: int = 1,
    ):
        self.gateway = gateway
        self.base_tools: List[Callable[..., Any]] = list(tools or [])
        self.skill_registry = skill_registry
        self.governance = governance
        # Model-proposed calls must cross the governed tool runtime. Raw Python
        # callables are schemas for the model, never an execution authorization.
        self.tool_execution_engine = tool_execution_engine
        self.tool_actor_id = tool_actor_id
        self.max_turns = max(1, int(max_turns or 8))
        self.min_quality_score = float(min_quality_score)
        self.max_self_corrections = max(0, int(max_self_corrections))

    @staticmethod
    def _normalize_role(role: Optional[str]) -> str:
        clean = (role or "general").strip().lower()
        return clean if clean in AGENT_ROLES else "general"

    def _check_role_permission(self, role: str) -> bool:
        if self.governance is None:
            return True
        needed = self.ROLE_REQUIRED_PERMISSION.get(role, "execute_safe")
        allowed = self.governance.has_permission(role, needed)
        if not allowed:
            self.governance.log_audit(
                actor_role=role,
                action="role_permission_check",
                status="denied",
                target=role,
                details={"required_permission": needed},
            )
        return allowed

    def _tools_for_role(self, role: str) -> Tuple[List[Callable[..., Any]], Dict[str, Callable[..., Any]]]:
        """يجمع الأدوات الأساسية مع المهارات المعتمدة للدور ويعيد القائمة وخريطة الأسماء."""
        tool_map: Dict[str, Callable[..., Any]] = {}
        ordered_tools: List[Callable[..., Any]] = []

        def is_registered(name: str) -> bool:
            if self.tool_execution_engine is None:
                return False
            router = getattr(self.tool_execution_engine, "router", None)
            resolve = getattr(router, "resolve", None)
            if not callable(resolve):
                return False
            try:
                resolve(name)
                return True
            except KeyError:
                return False

        for fn in self.base_tools:
            name = getattr(fn, "__name__", None)
            if callable(fn) and name and is_registered(name):
                tool_map[name] = fn
                ordered_tools.append(fn)

        if self.skill_registry is not None:
            for skill_fn in self.skill_registry.get_callable_skills_for_role(role):
                name = getattr(skill_fn, "__name__", None)
                if callable(skill_fn) and name and name not in tool_map and is_registered(name):
                    tool_map[name] = skill_fn
                    ordered_tools.append(skill_fn)

        return ordered_tools, tool_map

    @staticmethod
    def _plain_schema(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {str(key): GeoLinkAgentEngine._plain_schema(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [GeoLinkAgentEngine._plain_schema(item) for item in value]
        return value

    def _tool_specs_for_role(self, role_tools: List[Callable[..., Any]]) -> List[AgentToolSpec]:
        specs: List[AgentToolSpec] = []
        if self.tool_execution_engine is None:
            return specs
        router = getattr(self.tool_execution_engine, "router", None)
        resolve = getattr(router, "resolve", None)
        if not callable(resolve):
            return specs
        for fn in role_tools:
            name = getattr(fn, "__name__", None)
            if not name:
                continue
            try:
                definition = resolve(name).definition
            except KeyError:
                continue
            specs.append(AgentToolSpec(
                name=definition.name,
                description=definition.description,
                input_schema=self._plain_schema(definition.input_schema),
            ))
        return specs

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

    @staticmethod
    def _safe_trace_value(value: Any, depth: int = 0) -> Any:
        """Redact credential-like fields before arguments/results enter the UI trace."""
        if depth > 5:
            return "[depth-limited]"
        if isinstance(value, dict):
            safe = {}
            for key, item in list(value.items())[:50]:
                if re.search(r"(secret|token|password|api[_-]?key|authorization|cookie)", str(key), re.I):
                    safe[str(key)] = "[REDACTED]"
                else:
                    safe[str(key)] = GeoLinkAgentEngine._safe_trace_value(item, depth + 1)
            return safe
        if isinstance(value, (list, tuple)):
            return [GeoLinkAgentEngine._safe_trace_value(item, depth + 1) for item in value[:50]]
        if isinstance(value, str):
            return value[:500]
        if value is None or isinstance(value, (bool, int, float)):
            return value
        return "[unsupported]"

    def _execute_tool_call(
        self, tool_name: str, raw_args: Dict[str, Any],
        target_fn: Optional[Callable[..., Any]], active_role: str,
    ) -> Tuple[Dict[str, Any], bool]:
        """Execute only through ToolExecutionEngine; never invoke a model-visible callable directly."""
        if target_fn is None:
            return {
                "ok": False,
                "status": "denied",
                "error": f"الأداة '{tool_name}' غير متاحة للدور '{active_role}'.",
            }, False
        if self.tool_execution_engine is None:
            return {
                "ok": False,
                "status": "tool_runtime_unavailable",
                "error": "رُفض استدعاء الأداة: محرك الصلاحيات والموافقات غير موصول.",
            }, False
        call_args = self._coerce_arg_types(target_fn, raw_args)
        actor_id = self.tool_actor_id
        try:
            out = self.tool_execution_engine.execute(
                tool_name, call_args, actor_role=active_role, actor_id=actor_id,
            )
            if isinstance(out, dict) and out.get("status") == "approval_required":
                if not isinstance(actor_id, str) or not actor_id.strip():
                    return {"ok": False, "status": "approval_identity_unavailable",
                            "error": "لا توجد هوية منفذ موثوقة؛ لم يُنشأ طلب الموافقة."}, False
                registered = self.tool_execution_engine.router.resolve(tool_name)
                from approval_store import ApprovalStore
                definition = ApprovalStore.definition_payload(registered.definition)
                approval_store = self.tool_execution_engine.approval_store
                lookup = {
                    "tool_name": tool_name, "actor_role": active_role, "actor_id": actor_id,
                    "arguments": call_args, "definition": definition,
                }
                approved_id = (
                    approval_store.find_approved_request(**lookup)
                    if approval_store is not None and callable(getattr(approval_store, "find_approved_request", None))
                    else None
                )
                if approved_id:
                    out = self.tool_execution_engine.execute(
                        tool_name, call_args, actor_role=active_role, actor_id=actor_id,
                        approval_request_id=approved_id,
                    )
                else:
                    pending_id = (
                        approval_store.find_pending_request(**lookup)
                        if approval_store is not None and callable(getattr(approval_store, "find_pending_request", None))
                        else None
                    )
                    request = ({"ok": True, "request_id": pending_id} if pending_id else
                        self.tool_execution_engine.request_approval(
                            tool_name, call_args, actor_role=active_role,
                            requested_by=actor_id,
                        ))
                    if request.get("ok"):
                        out = {
                            "ok": False, "status": "approval_pending",
                            "approval_request_id": request.get("request_id"),
                            "message": "تم حفظ طلب موافقة بشرية؛ لم يُنفذ الإجراء.",
                        }
                    else:
                        out = {
                            "ok": False, "status": request.get("status", "approval_unavailable"),
                            "message": "تعذر إنشاء طلب الموافقة؛ لم يُنفذ الإجراء.",
                        }
            if isinstance(out, dict):
                return out, out.get("ok", True) is not False
            return {"ok": True, "result": out}, True
        except Exception as exc:
            return {
                "ok": False,
                "status": "tool_runtime_error",
                "error": f"تعذر إكمال التحقق والتنفيذ ({type(exc).__name__}).",
            }, False

    @staticmethod
    def _symbolic_verify(
        prompt: str,
        answer: str,
        trace: List[Dict[str, Any]],
        role: str,
    ) -> Dict[str, Any]:
        """
        طبقة تحقق رمزي حتمية (Neuro-Symbolic Rule Checker) تتحقق من القواعد المنطقية،
        وسلامة الأدوات، ومطابقة متطلبات الدور قبل اعتماد النتيجة.
        """
        violations: List[str] = []
        symbolic_checks: List[Dict[str, Any]] = []

        clean_answer = (answer or "").strip()
        non_empty_ok = len(clean_answer) >= 20
        symbolic_checks.append({"rule": "non_trivial_response", "passed": non_empty_ok})
        if not non_empty_ok:
            violations.append("الإجابة قصيرة جداً أو فارغة ولا تكفي كتحقق مكتمل.")

        failed_tools = [t.get("tool", "unknown") for t in trace if t.get("ok") is False]
        tools_ok = len(failed_tools) == 0
        symbolic_checks.append(
            {
                "rule": "no_failed_tool_calls",
                "passed": tools_ok,
                "failed_tools": failed_tools,
            }
        )
        if not tools_ok:
            violations.append(f"فشلت بعض استدعاءات الأدوات: {', '.join(failed_tools)}.")

        # قاعدة رمزية للتحقق من النسب المئوية أو الاحتمالات إن وُجدت في الرد
        pct_matches = re.findall(r"(\d+(?:\.\d+)?)\s*%", clean_answer)
        pct_ok = True
        for raw_pct in pct_matches:
            try:
                val = float(raw_pct)
                if not math.isfinite(val) or val < 0.0:
                    pct_ok = False
                    break
            except ValueError:
                pct_ok = False
                break
        symbolic_checks.append({"rule": "finite_percentages", "passed": pct_ok})
        if not pct_ok:
            violations.append("تحتوي الإجابة على قيمة نسبة مئوية غير صالحة أو سالبة.")

        # قاعدة رمزية لدور المختبر (tester): يُفضّل ذكر خطوات تحقق أو حالات حدية أو نتائج اختبار
        if role == "tester":
            tester_markers = ("تحقق", "اختبار", "حدّي", "حدية", "خطأ", "نتيجة", "verify", "test", "edge")
            tester_ok = any(m in clean_answer.lower() for m in tester_markers)
            symbolic_checks.append({"rule": "tester_verification_markers", "passed": tester_ok})
            if not tester_ok:
                violations.append("دور tester يتطلب توضيح خطوات التحقق أو الحالات الحدية أو نتائج الاختبار.")

        return {
            "passed": len(violations) == 0,
            "violations": violations,
            "checks": symbolic_checks,
        }

    def evaluate_output(
        self,
        prompt: str,
        answer: str,
        trace: List[Dict[str, Any]],
        role: str = "general",
    ) -> Dict[str, Any]:
        """
        يقيّم جودة المخرج ذاتياً (Self-Verification + Evaluation) ويجمع التقييم الرمزي
        مع مؤشرات الكتلة والهيكلة وسلامة الأدوات لإنتاج درجة (0 إلى 100).
        """
        symbolic = self._symbolic_verify(prompt=prompt, answer=answer, trace=trace, role=role)
        clean_answer = (answer or "").strip()

        score = 0.0
        notes: List[str] = []

        if len(clean_answer) >= 40:
            score += 30.0
        elif len(clean_answer) >= 20:
            score += 18.0
            notes.append("المخرج مختصر؛ يُستحسن تفصيل الخطوات أو الأدلة.")
        else:
            notes.append("المخرج غير مكتمل أو قصير جداً.")

        has_structure = ("\n" in clean_answer) or ("-" in clean_answer) or ("*" in clean_answer) or ("#" in clean_answer)
        if has_structure:
            score += 20.0
        else:
            score += 10.0
            notes.append("تنظيم المخرج بنقاط أو عناوين يزيد وضوحه.")

        failed_count = sum(1 for t in trace if t.get("ok") is False)
        if trace:
            if failed_count == 0:
                score += 25.0
            else:
                score += 5.0
                notes.append(f"يوجد {failed_count} استدعاء أداة فاشل في مسار التنفيذ.")
        else:
            score += 15.0

        if symbolic["passed"]:
            score += 25.0
        else:
            score = min(score, 55.0)
            notes.extend(symbolic["violations"])

        final_score = round(min(100.0, max(0.0, score)), 2)
        passed = symbolic["passed"] and final_score >= self.min_quality_score

        return {
            "passed": passed,
            "score": final_score,
            "threshold": self.min_quality_score,
            "symbolic": symbolic,
            "notes": notes,
        }

    def ask_with_trace(
        self,
        prompt: str,
        mode: str = "متكيف",
        role: str = "general",
        context_note: str = "",
    ) -> Dict[str, Any]:
        """يشغّل حلقة استدعاء الأدوات لوكيل بدور محدد مع تحقق ذاتي وتصحيح تلقائي محدود."""
        active_role = self._normalize_role(role)
        if not self._check_role_permission(active_role):
            effective_mode = mode if mode in getattr(self.gateway, "MODE_PROFILES", {}) else "متكيف"
            return {
                "answer": "رُفض تنفيذ المهمة: الدور الحالي لا يملك الصلاحية المطلوبة.",
                "trace": [],
                "role": active_role,
                "mode": effective_mode,
                "evaluation": {
                    "passed": False,
                    "score": 0.0,
                    "threshold": self.min_quality_score,
                    "symbolic": {
                        "passed": False,
                        "violations": ["role_permission_denied"],
                        "checks": [{"rule": "role_permission", "passed": False}],
                    },
                    "notes": ["لم يتم استدعاء النموذج أو تنفيذ أي أداة."],
                },
                "corrections_used": 0,
                "denied": True,
            }

        role_tools, tool_map = self._tools_for_role(active_role)
        role_prefix = self.ROLE_INSTRUCTIONS.get(active_role, self.ROLE_INSTRUCTIONS["general"])
        effective_mode = mode if mode in self.gateway.MODE_PROFILES else "متكيف"

        composed_prompt = f"[{role_prefix}]\n"
        if context_note:
            composed_prompt += f"[سياق إضافي: {context_note}]\n"
        composed_prompt += f"\n{prompt}"

        trace: List[Dict[str, Any]] = []
        final_answer = ""
        evaluation: Dict[str, Any] = {}
        corrections_used = 0

        for attempt in range(self.max_self_corrections + 1):
            attempt_prompt = composed_prompt
            if attempt > 0 and evaluation.get("notes"):
                feedback = "\n".join(f"- {n}" for n in evaluation["notes"])
                attempt_prompt = (
                    f"{composed_prompt}\n\n"
                    f"[ملاحظات التحقق الذاتي والمنطق الرمزي — أعد الصياغة وحسّن النتيجة لمعالجة الآتي:]\n{feedback}"
                )

            messages: List[AgentMessage] = [
                AgentMessage(role="user", content=attempt_prompt)
            ]
            tool_specs = self._tool_specs_for_role(role_tools)

            attempt_answer = ""
            for turn in range(1, self.max_turns + 1):
                generate_agent_step = getattr(self.gateway, "generate_agent_step", None)
                if not callable(generate_agent_step):
                    raise TypeError("gateway must implement the AgentModelGateway protocol")
                response = generate_agent_step(
                    messages=messages,
                    tools=tool_specs if tool_specs else None,
                    mode=effective_mode,
                )

                fn_calls = list(getattr(response, "tool_calls", ()) or ())
                if not fn_calls:
                    attempt_answer = str(getattr(response, "content", "") or "").strip()
                    break

                messages.append(AgentMessage(
                    role="assistant",
                    content=str(getattr(response, "content", "") or ""),
                    tool_calls=tuple(fn_calls),
                    provider_payload=getattr(response, "provider_payload", None),
                ))

                for fc in fn_calls:
                    tool_name = getattr(fc, "name", "")
                    raw_args = dict(getattr(fc, "arguments", None) or {})
                    target_fn = tool_map.get(tool_name)

                    exec_result, ok_flag = self._execute_tool_call(
                        tool_name, raw_args, target_fn, active_role,
                    )

                    trace.append(
                        {
                            "turn": turn,
                            "attempt": attempt + 1,
                            "role": active_role,
                            "tool": tool_name,
                            "args": self._safe_trace_value(raw_args),
                            "result": self._safe_trace_value(exec_result),
                            "ok": ok_flag,
                        }
                    )
                    messages.append(AgentMessage(
                        role="tool",
                        content=json.dumps(exec_result, ensure_ascii=False, allow_nan=False),
                        tool_call_id=getattr(fc, "id", None),
                        name=tool_name,
                        is_error=not ok_flag,
                    ))

            if not attempt_answer:
                attempt_answer = "تم تنفيذ الخطوات المتاحة؛ راجع سجل الأدوات للتفاصيل الدقيقة."

            final_answer = attempt_answer
            evaluation = self.evaluate_output(
                prompt=prompt,
                answer=final_answer,
                trace=trace,
                role=active_role,
            )

            if evaluation["passed"] or attempt == self.max_self_corrections:
                break
            corrections_used += 1

        if self.governance is not None:
            self.governance.log_audit(
                actor_role=active_role,
                action="agent_ask_verified",
                status="passed" if evaluation.get("passed") else "flagged",
                target=active_role,
                details={
                    "score": evaluation.get("score"),
                    "corrections_used": corrections_used,
                    "tool_calls": len(trace),
                },
            )

        return {
            "answer": final_answer,
            "trace": trace,
            "role": active_role,
            "mode": effective_mode,
            "evaluation": evaluation,
            "corrections_used": corrections_used,
        }

    def delegate_to_specialist(
        self,
        specialist_role: str,
        task: str,
        context: str = "",
        mode: str = "متكيف",
    ) -> Dict[str, Any]:
        """يفوّض مهمة فرعية إلى وكيل متخصص بدور محدد ويعيد نتيجته ومسار أدواته وتقييمه."""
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
        """ينفّذ هدفاً عبر سلسلة من الأدوار المتخصصة وينسّق مخرجاتها في تقرير موحد مع التقييم."""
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
            stage_eval = stage_res.get("evaluation", {})

            stages.append(
                {
                    "step": idx,
                    "role": role_name,
                    "output": stage_output,
                    "trace": stage_trace,
                    "evaluation": stage_eval,
                }
            )
            combined_trace.extend(stage_trace)
            accumulated_notes.append(f"[{role_name}]: {stage_output[:1200]}")

        sections: List[str] = [f"### تقرير سير عمل الفريق للهدف:\n{goal}\n"]
        for st in stages:
            ev_score = st.get("evaluation", {}).get("score", "N/A")
            sections.append(
                f"#### المرحلة {st['step']}: `{st['role']}` (تقييم الجودة: {ev_score}/100)\n{st['output']}"
            )

        avg_score = (
            round(
                sum(float(st.get("evaluation", {}).get("score", 0.0)) for st in stages) / len(stages),
                2,
            )
            if stages
            else 0.0
        )

        return {
            "answer": "\n\n---\n\n".join(sections),
            "stages": stages,
            "trace": combined_trace,
            "roles_order": ordered_roles,
            "average_quality_score": avg_score,
        }
