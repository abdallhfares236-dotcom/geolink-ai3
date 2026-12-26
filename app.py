import os
import tempfile
from pathlib import Path
import streamlit as st

from agent_engine import GeoLinkAgentEngine
from chat_actor_identity import chat_actor_id
from background_task_service import recent_background_jobs, submit_background_task, submit_background_goal
from evolution_manager import EvolutionManager
from governance import GovernanceManager
from math_engine import MATH_TOOLS
from agent_gateway_factory import (
    GEMINI_DEFAULT_MODEL, OPENROUTER_FREE_PREFIX, available_agent_models, create_agent_gateway,
)
from skill_registry import AGENT_ROLES, SkillRegistry
from task_and_chat_manager import WorkspaceStore
from tools import CONNECTOR_TOOLS, generate_image_file, read_tabular_or_json_file
from queue_backend_factory import create_queue_from_environment
from postgres_agent_evaluation import create_agent_evaluation_ledger_from_environment
from approval_store_factory import create_approval_service_from_environment
from streamlit_approval_identity import resolve_streamlit_approver
from continuity_backend_factory import create_institutional_continuity
from api_integration_engine import ApiIntegrationEngine
from api_chat_commands import handle_api_chat_command
from governed_chat_runtime_factory import build_governed_chat_tool_runtime

ROLE_LABELS = {
    "general": "عام / منسّق (general)",
    "coder": "البرمجة والهندسة (coder)",
    "researcher": "البحث والتحليل (researcher)",
    "ui_builder": "الواجهات والمواقع (ui_builder)",
    "tester": "الاختبار وضمان الجودة (tester)",
}

TEAM_ROLES_DEFAULT = ["researcher", "coder", "ui_builder", "tester"]
MODEL_OPTIONS = available_agent_models(os.environ)

st.set_page_config(
    page_title="GeoLink AI",
    page_icon="✦",
    layout="wide",
)

st.markdown(
    """
    <style>
    [data-testid="stMainBlockContainer"] {
        direction: rtl;
        text-align: right;
    }
    [data-testid="stSidebarContent"] {
        direction: rtl;
        text-align: right;
        overflow-x: hidden !important;
    }
    .stChatMessage, .stMarkdown, .stTextInput, .stTextArea, .stSelectbox {
        direction: rtl;
        text-align: right;
    }
    pre, code {
        direction: ltr;
        text-align: left;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

governance = GovernanceManager("workspace_data")
store = WorkspaceStore("workspace_data", governance=governance)
registry = SkillRegistry(
    skills_dir="custom_skills",
    registry_file="workspace_data/skills_registry.json",
    governance=governance,
)
evolution = EvolutionManager(registry=registry, governance=governance)
background_queue = create_queue_from_environment(
    database_path=os.getenv("GEOLINK_DB_PATH", "data/geolink_jobs.sqlite3")
)
continuity_store = create_institutional_continuity(os.environ)
evaluation_ledger = create_agent_evaluation_ledger_from_environment()


def _tool_approver_principal():
    user = getattr(st, "user", None)
    allowlist = os.getenv("GEOLINK_TOOL_APPROVER_ALLOWLIST", "").split(",")
    return resolve_streamlit_approver(user, allowlist)


tool_approval_service = create_approval_service_from_environment(
    sqlite_path=os.getenv("GEOLINK_APPROVAL_SQLITE_PATH", "workspace_data/approvals.sqlite3"),
    principal_provider=_tool_approver_principal,
)

def _tool_actor_principal(chat_id: str):
    """Derive an opaque actor identity from the authenticated user and this chat."""
    user = getattr(st, "user", None)
    if getattr(user, "is_logged_in", False) is not True:
        return {"authenticated": False}
    subject = getattr(user, "sub", None)
    actor_id = chat_actor_id(subject, chat_id)
    if actor_id is None:
        return {"authenticated": False}
    return {"authenticated": True, "subject": actor_id}


base_tools = [*CONNECTOR_TOOLS, *MATH_TOOLS]
# OpenAPI specs submitted in chat are parsed and stored as declarative contracts only.
api_integration = ApiIntegrationEngine(registry_path="workspace_data/api_tool_contracts.json")
api_key_ready = bool(os.getenv("GEMINI_API_KEY"))

if "active_chat_id" not in st.session_state:
    existing = store.list_chats()
    if existing:
        st.session_state.active_chat_id = existing[0]["id"]
    else:
        new_chat = store.create_chat(title="محادثة جديدة", mode="متكيف")
        st.session_state.active_chat_id = new_chat["id"]

current_chat = store.load_chat(st.session_state.active_chat_id)
if not current_chat:
    current_chat = store.create_chat(title="محادثة جديدة", mode="متكيف")
    st.session_state.active_chat_id = current_chat["id"]

if "role" not in current_chat or current_chat["role"] not in AGENT_ROLES:
    current_chat["role"] = "general"
    store.save_chat(current_chat)


def _get_or_create_engine(model: str, chat_id: str) -> GeoLinkAgentEngine:
    if (
        "agent" not in st.session_state
        or st.session_state.get("agent_chat_id") != chat_id
        or st.session_state.get("agent_model") != model
    ):
        gateway = create_agent_gateway(model, environ=os.environ)
        agent_tools = base_tools
        agent_skill_registry = registry
        runtime_kwargs = {}
        try:
            governed_runtime = build_governed_chat_tool_runtime(
                api_integration=api_integration,
                approval_store=tool_approval_service,
                environ=os.environ,
            )
        except Exception as exc:
            # A failed governed runtime must never fall back to legacy live tools.
            st.error(f"تعذر تفعيل محرك الأدوات المحكوم؛ عُطّلت الأدوات لهذه الجلسة ({type(exc).__name__}).")
            agent_tools = []
            agent_skill_registry = None
        else:
            if governed_runtime is not None:
                tool_execution_engine, agent_tools, audit_store, runtime_meta = governed_runtime
                st.session_state.agent_tool_audit_store = audit_store
                st.session_state.agent_tool_runtime_meta = runtime_meta
                # Skills and connectors remain unavailable until each has its own
                # declarative contract and reviewed handler in the governed registry.
                agent_skill_registry = None
                runtime_kwargs = {
                    "tool_execution_engine": tool_execution_engine,
                    "actor_context_provider": lambda: _tool_actor_principal(chat_id),
                }
        st.session_state.agent = GeoLinkAgentEngine(
            gateway=gateway,
            tools=agent_tools,
            skill_registry=agent_skill_registry,
            governance=governance,
            max_turns=8,
            evaluation_ledger=evaluation_ledger,
            **runtime_kwargs,
        )
        st.session_state.agent_chat_id = chat_id
        st.session_state.agent_model = model
        # Refresh institutional handoff only when a new chat/model engine is created.
        # The handoff is untrusted context and never grants permissions.
        st.session_state.agent_continuity_context = continuity_store.build_agent_context()
    return st.session_state.agent


def _render_images_from_message(msg: dict) -> None:
    if msg.get("image_path") and Path(msg["image_path"]).exists():
        st.image(msg["image_path"], caption=msg.get("image_caption") or "صورة")
    for step in msg.get("trace") or []:
        res = step.get("result") or {}
        img_p = res.get("image_path")
        if img_p and Path(img_p).exists():
            st.image(img_p, caption=step.get("tool") or "صورة")


def _render_trace(trace_items: list, evaluation: dict | None = None) -> None:
    if show_trace and (trace_items or evaluation):
        with st.expander("خطوات التنفيذ والأدوات والتحقق"):
            if evaluation:
                st.caption(
                    f"الجودة والتحقق الرمزي: `{evaluation.get('score', '-')}/100` | "
                    f"الحالة: `{'ناجح' if evaluation.get('passed') else 'يحتاج مراجعة'}`"
                )
            for step in trace_items or []:
                badge = "✅" if step.get("ok") else "⚠️"
                role_tag = f" | الدور: `{step['role']}`" if step.get("role") else ""
                st.markdown(f"**{badge} الخطوة {step.get('turn')}{role_tag}: `{step.get('tool')}`**")
                st.json({"args": step.get("args"), "result": step.get("result")})


def _run_no_gemini_mode(prompt_text: str, attached_path: str | None) -> tuple[str, list, str | None]:
    trace: list = []
    img_out: str | None = None

    if attached_path:
        suffix = Path(attached_path).suffix.lower()
        if suffix in (".png", ".jpg", ".jpeg", ".webp"):
            img_out = attached_path
            trace.append(
                {
                    "turn": 1,
                    "role": current_chat.get("role", "general"),
                    "tool": "read_tabular_or_json_file",
                    "ok": True,
                    "args": {"file_path": attached_path},
                    "result": {"ok": True, "image_path": attached_path},
                }
            )
            return f"تم استلام وعرض الصورة المرفقة: `{Path(attached_path).name}`.", trace, img_out

        file_res = read_tabular_or_json_file(attached_path, max_rows=20)
        trace.append(
            {
                "turn": 1,
                "role": current_chat.get("role", "general"),
                "tool": "read_tabular_or_json_file",
                "ok": bool(file_res.get("ok")),
                "args": {"file_path": attached_path},
                "result": file_res,
            }
        )
        if file_res.get("ok"):
            cols = file_res.get("columns") or file_res.get("keys") or []
            rows_cnt = file_res.get("total_rows") or file_res.get("total_items") or ""
            return (
                f"تمت قراءة الملف `{Path(attached_path).name}` في الوضع المحلي (بدون Gemini).\n"
                f"- النوع: `{file_res.get('format')}`\n"
                f"- السجلات/العناصر: `{rows_cnt}`\n"
                f"- الحقول/الأعمدة: `{cols}`",
                trace,
                None,
            )

    if any(k in prompt_text for k in ("صورة", "ارسم", "ولّد صورة", "image", "draw")):
        gen_res = generate_image_file(prompt=prompt_text)
        trace.append(
            {
                "turn": 1,
                "role": current_chat.get("role", "general"),
                "tool": "generate_image_file",
                "ok": bool(gen_res.get("ok")),
                "args": {"prompt": prompt_text},
                "result": gen_res,
            }
        )
        if gen_res.get("ok") and gen_res.get("image_path"):
            return "تم توليد الصورة وحفظها وعرضها أدناه:", trace, gen_res["image_path"]
        return f"تعذر توليد الصورة في الوضع المحلي: {gen_res.get('error')}", trace, None

    return (
        "الوضع الحالي هو **بدون Gemini (وضع محلي)**. يمكنك إرفاق ملف (`CSV` / `JSON` / `TXT` / صورة) "
        "أو طلب توليد صورة، أو التبديل إلى نموذج Gemini من الشريط الجانبي للتفكير والحوار الكامل.",
        trace,
        None,
    )


# --- الشريط الجانبي ---
with st.sidebar:
    st.markdown("### ✦ GeoLink AI")

    if st.button("✎ محادثة جديدة", use_container_width=True):
        fresh = store.create_chat(
            title="محادثة جديدة",
            mode=current_chat.get("mode", "متكيف"),
        )
        fresh["role"] = current_chat.get("role", "general")
        store.save_chat(fresh)
        st.session_state.active_chat_id = fresh["id"]
        st.session_state.pop("agent", None)
        st.rerun()

    model_name = st.selectbox(
        "النموذج",
        options=MODEL_OPTIONS,
        index=0,
    )
    no_gemini_mode = model_name.startswith("بدون Gemini")

    modes = ["متكيف", "تحليل أعمق", "برمجة ومهام معقدة", "تخطيط ومهام طويلة"]
    selected_mode = st.selectbox(
        "وضع العمل",
        options=modes,
        index=modes.index(current_chat["mode"]) if current_chat.get("mode") in modes else 0,
    )
    if selected_mode != current_chat.get("mode"):
        current_chat["mode"] = selected_mode
        store.save_chat(current_chat)

    selected_role = st.selectbox(
        "دور الوكيل",
        options=list(AGENT_ROLES),
        format_func=lambda r: ROLE_LABELS.get(r, r),
        index=list(AGENT_ROLES).index(current_chat.get("role", "general")),
    )
    if selected_role != current_chat.get("role"):
        current_chat["role"] = selected_role
        store.save_chat(current_chat)

    show_trace = st.toggle("إظهار خطوات الأدوات", value=True)

    if no_gemini_mode:
        st.caption("● وضع بدون Gemini (محلي / أدوات مباشرة)")
    elif model_name.startswith(OPENROUTER_FREE_PREFIX):
        st.caption("● مسار OpenRouter المجاني — مفعل بسياسة النشر والمفتاح")
    elif api_key_ready:
        st.caption("● متصل بـ Gemini API")
    else:
        st.warning("اضبط GEMINI_API_KEY أو اختر وضع بدون Gemini.")

    # --- تشغيل سير عمل الفريق المتعدد الوكلاء ---
    st.markdown("---")
    st.markdown("#### فريق الوكلاء (run_team_workflow)")
    with st.expander("تشغيل هدف عبر فريق الوكلاء", expanded=False):
        team_goal = st.text_area(
            "الهدف المطلوب تنفيذه من الفريق",
            placeholder="مثال: تحليل بيانات أو تصميم نظام وإعداد خطة تنفيذ واختبار...",
            height=90,
        )
        team_roles = st.multiselect(
            "أدوار الفريق (بالترتيب)",
            options=TEAM_ROLES_DEFAULT,
            default=TEAM_ROLES_DEFAULT,
        )
        run_team_btn = st.button(
            "🚀 تشغيل سير عمل الفريق",
            use_container_width=True,
            disabled=(not api_key_ready and not no_gemini_mode),
        )
        if run_team_btn:
            if not team_goal.strip():
                st.warning("اكتب هدفاً واضحاً أولاً.")
            elif no_gemini_mode:
                st.info("تشغيل فريق الوكلاء يتطلب اختيار نموذج Gemini نشط.")
            else:
                chosen_roles = team_roles or TEAM_ROLES_DEFAULT
                eng = _get_or_create_engine(model_name, current_chat["id"])
                current_chat["messages"].append(
                    {
                        "role": "user",
                        "content": f"[سير عمل الفريق — الأدوار: {', '.join(chosen_roles)}]\n{team_goal.strip()}",
                    }
                )
                if current_chat.get("title") == "محادثة جديدة":
                    current_chat["title"] = team_goal.strip()[:36]
                store.save_chat(current_chat)

                with st.spinner("ينفّذ فريق الوكلاء المراحل بالتسلسل..."):
                    wf_out = eng.run_team_workflow(
                        goal=team_goal.strip(),
                        roles_order=chosen_roles,
                        mode=current_chat.get("mode", "تخطيط ومهام طويلة"),
                    )

                current_chat["messages"].append(
                    {
                        "role": "assistant",
                        "content": wf_out.get("answer", "تم تنفيذ سير عمل الفريق."),
                        "trace": wf_out.get("trace", []),
                    }
                )
                store.save_chat(current_chat)
                st.rerun()

    # --- عرض المهارات المسجلة في السجل المركزي ---
    st.markdown("---")
    st.markdown("#### سجل المهارات المسجلة")
    filter_by_role = st.checkbox("إظهار مهارات الدور النشط فقط", value=True)
    registered_skills = registry.list_skills(role=selected_role if filter_by_role else None)

    if not registered_skills:
        st.caption("لا توجد مهارات مسجلة حالياً لهذا الاختيار.")
    else:
        for sk in registered_skills:
            verified_badge = "✅" if sk.get("verified") else "⚠️"
            roles_str = ", ".join(sk.get("roles", []))
            with st.expander(f"{verified_badge} {sk.get('name')} ({sk.get('func_name')})"):
                st.caption(f"الأدوار: `{roles_str}`")
                if sk.get("description"):
                    st.write(sk["description"])
                src_eval = sk.get("source_evaluation", {})
                if src_eval:
                    st.caption(
                        f"المصدر: {src_eval.get('source', '-')} | "
                        f"الرخصة: {src_eval.get('license', '-')} | "
                        f"الثقة: {src_eval.get('trust_score', '-')}/100"
                    )

    # --- الحوكمة والموافقات البشرية وسجل التدقيق ---
    st.markdown("---")
    st.markdown("#### الحوكمة والموافقات البشرية")
    pending_approvals = registry.list_skill_approval_requests(status="pending")
    with st.expander(f"طلبات الموافقة المعلقة ({len(pending_approvals)})", expanded=bool(pending_approvals)):
        if not pending_approvals:
            st.caption("لا توجد طلبات موافقة معلقة حالياً.")
        else:
            st.info(
                "عرض الطلبات متاح، لكن اعتمادها أو رفضها معطّل حتى ربط "
                "مزود هوية ومصادقة إدارية موثوق. لا تُعامل تسمية الدور أو "
                "النقر على الواجهة كإثبات هوية بشرية."
            )
        for req in pending_approvals[:10]:
            st.markdown(f"**ترقية مهارة → `{req.get('request_id')}`**")
            st.caption(
                f"المهارة مقدمة من الدور `{req.get('actor_role')}` | "
                f"تنتهي: `{req.get('expires_at')}`"
            )
        if pending_approvals and not registry.approval_service.is_configured:
            st.warning(
                "طلبات الاعتماد محفوظة في SQLite، لكن قرارات الاعتماد متوقفة "
                "حتى ربط مزود هوية موثوق. لا توجد أزرار اعتماد وهمية."
            )

    # Durable tool approvals are separate from portable-skill promotion requests.
    tool_pending = [
        request for request in tool_approval_service.list_requests(status="pending", limit=200)
        if not str(request.get("tool_name", "")).startswith("skill.")
    ][:25]
    principal_ready = _tool_approver_principal().get("authenticated") is True
    with st.expander(f"موافقات تنفيذ الأدوات ({len(tool_pending)})", expanded=bool(tool_pending)):
        if not tool_pending:
            st.caption("لا توجد طلبات موافقة على تنفيذ أدوات حالياً.")
        else:
            st.caption(
                "تُعرض بيانات تعريفية فقط؛ لا تُعرض وسائط التنفيذ الحساسة. "
                "قرارات الموافقة متاحة حصراً لهوية OIDC مسجلة في قائمة السماح."
            )
            if not principal_ready:
                st.warning(
                    "المراجعة متاحة للقراءة فقط. أضف subject أو البريد الموثق إلى "
                    "GEOLINK_TOOL_APPROVER_ALLOWLIST بعد إعداد تسجيل الدخول OIDC."
                )
            for request in tool_pending:
                st.markdown(f"**`{request.get('tool_name', 'unknown')}`**")
                st.caption(
                    f"الطلب: `{request.get('request_id')}` | "
                    f"المنفذ: `{request.get('requested_by', '-')}` | "
                    f"انتهاء الصلاحية: `{request.get('expires_at', '-')}`"
                )
                approve_col, reject_col = st.columns(2)
                with approve_col:
                    if st.button(
                        "اعتماد الطلب",
                        key=f"tool_approve_{request.get('request_id')}",
                        disabled=not principal_ready,
                        use_container_width=True,
                    ):
                        outcome = tool_approval_service.decide(
                            request["request_id"], decision="approve",
                            reason="Approved through authenticated GeoLink OIDC inbox",
                        )
                        if outcome.get("ok"):
                            st.success("تم اعتماد الطلب؛ لم تُنفذ الأداة تلقائياً.")
                        else:
                            st.error(f"تعذر الاعتماد: {outcome.get('status', 'unknown')}")
                        st.rerun()
                with reject_col:
                    if st.button(
                        "رفض الطلب",
                        key=f"tool_reject_{request.get('request_id')}",
                        disabled=not principal_ready,
                        use_container_width=True,
                    ):
                        outcome = tool_approval_service.decide(
                            request["request_id"], decision="reject",
                            reason="Rejected through authenticated GeoLink OIDC inbox",
                        )
                        if outcome.get("ok"):
                            st.success("تم رفض الطلب.")
                        else:
                            st.error(f"تعذر الرفض: {outcome.get('status', 'unknown')}")
                        st.rerun()

    with st.expander("سجل التدقيق (Audit Log)", expanded=False):
        for ev in governance.list_audit_events(limit=12):
            st.caption(
                f"[{ev.get('status')}] {ev.get('actor_role')} → `{ev.get('action')}` ({ev.get('target', '-')})"
            )

    # --- العزل والتطوير الذاتي المنضبط ---
    st.markdown("---")
    st.markdown("#### العزل والتطوير المنضبط (Sandbox)")
    staged_list = registry.list_staged_skills()
    if staged_list:
        with st.expander(f"مهارات في بيئة العزل ({len(staged_list)})", expanded=False):
            for stg in staged_list:
                st.write(f"`{stg.get('name')}` — ناجحة: `{stg.get('sandbox_passed')}`")
                if stg.get("approval_request_id"):
                    st.caption(f"طلب الاعتماد الدائم: `{stg.get('approval_request_id')}`")
                if stg.get("sandbox_passed"):
                    if st.button(f"طلب ترقية {stg['name']}", key=f"prom_{stg['name']}", use_container_width=True):
                        registry.promote_staged_skill(
                            stg["name"],
                            actor_role=current_chat.get("role", "coder"),
                            require_human_approval=True,
                        )
                        st.rerun()

    with st.expander("اقتراح مهارة واختبارها في Sandbox", expanded=False):
        prop_skill = st.text_input("اسم المهارة (إنجليزي/أرقام)", placeholder="risk_ratio_check")
        prop_func = st.text_input("اسم الدالة داخل الكود", placeholder="check_risk_ratio")
        prop_rationale = st.text_input("سبب التطوير / الفائدة", placeholder="حساب نسبة المخاطر بأمان")
        prop_code = st.text_area(
            "كود Python للدالة (دون مكتبات محظورة)",
            height=110,
            value="def check_risk_ratio(numerator: float, denominator: float) -> dict:\n    if denominator == 0:\n        return {'ok': False, 'error': 'المقام يساوي صفراً'}\n    return {'ok': True, 'ratio': round(numerator / denominator, 4)}\n",
        )
        if st.button("اختبار في العزل وطلب اعتماد", use_container_width=True):
            res = evolution.propose_and_sandbox_skill(
                skill_name=prop_skill,
                func_name=prop_func,
                python_code=prop_code,
                roles=[current_chat.get("role", "coder"), "tester"],
                description=prop_rationale or "مهارة مقترحة عبر التطوير الذاتي المنضبط",
                rationale=prop_rationale,
                actor_role=current_chat.get("role", "coder"),
            )
            p_info = res.get("proposal") or {}
            if p_info.get("sandbox_passed"):
                st.success(f"اجتازت العزل (التقييم: {p_info.get('evaluation_score')}/100) وأُرسلت للموافقة البشرية.")
            else:
                st.error(f"لم تجتز العزل: {p_info.get('error')}")
            st.rerun()

    # --- سجل المحادثات ---
    st.markdown("---")
    st.markdown("#### سجل المحادثات")
    for ch in store.list_chats():
        col1, col2 = st.columns([5, 1])
        if col1.button(ch["title"], key=f"open_{ch['id']}", use_container_width=True):
            st.session_state.active_chat_id = ch["id"]
            st.session_state.pop("agent", None)
            st.rerun()
        if col2.button("×", key=f"del_{ch['id']}"):
            store.delete_chat(ch["id"], actor_role=current_chat.get("role", "general"))
            if st.session_state.active_chat_id == ch["id"]:
                st.session_state.pop("active_chat_id", None)
                st.session_state.pop("agent", None)
            st.rerun()

    # --- طابور التنفيذ الخلفي المرتبط بالعامل المستقل ---
    st.markdown("---")
    st.markdown("#### طابور التنفيذ الخلفي")
    if st.button("↻ تحديث حالة المهام الخلفية", key="refresh_background_jobs", use_container_width=True):
        st.rerun()
    background_jobs = recent_background_jobs(background_queue, limit=8)
    if not background_jobs:
        st.caption("لا توجد مهام خلفية مسجلة بعد.")
    else:
        for bg_job in background_jobs:
            status_labels = {
                "queued": "في قائمة الانتظار",
                "running": "قيد التنفيذ",
                "completed": "مكتملة",
                "failed": "فشلت",
            }
            status_label = status_labels.get(bg_job.get("status"), bg_job.get("status"))
            with st.expander(f"{status_label} · {bg_job.get('objective') or bg_job.get('id')}"):
                st.caption(f"معرّف المهمة: `{bg_job.get('id')}` | المحاولات: `{bg_job.get('attempts')}`")
                if bg_job.get("summary"):
                    if bg_job.get("is_mock") is True:
                        st.info("هذه نتيجة محاكاة وليست استدلالاً من نموذج ذكاء اصطناعي.")
                    st.write(bg_job["summary"])
                if bg_job.get("last_error"):
                    st.warning(bg_job["last_error"])

    # --- مهام طويلة الأمد (Durable Execution) ---
    st.markdown("---")
    st.markdown("#### مهام طويلة الأمد")
    with st.expander("إنشاء مهمة طويلة جديدة"):
        goal_txt = st.text_input("الهدف العام للمهمة")
        steps_txt = st.text_area(
            "الخطوات (كل سطر خطوة)",
            placeholder="1. فحص المصادر والبيانات\n2. تنفيذ الحسابات والتحليل\n3. صياغة التقرير النهائي",
        )
        if st.button("بدء المهمة", use_container_width=True):
            steps_list = [s.strip() for s in steps_txt.splitlines() if s.strip()]
            if goal_txt.strip() and steps_list:
                store.create_long_job(
                    goal_txt.strip(),
                    steps_list,
                    actor_role=current_chat.get("role", "general"),
                )
                st.rerun()

    for job in store.list_jobs()[:5]:
        done_cnt = sum(1 for s in job["steps"] if s["done"])
        tot_cnt = len(job["steps"])
        with st.expander(f"{job['goal']} ({done_cnt}/{tot_cnt} — {job['status']})"):
            for s in job["steps"]:
                icon = "✅" if s["done"] else "⏳"
                st.write(f"{icon} {s['index'] + 1}. {s['title']}")
                if s.get("output"):
                    st.caption(f"النتيجة: {str(s['output'])[:180]}")

            if job.get("status") != "completed":
                if st.button(
                    "استئناف المهمة بأمان",
                    key=f"resume_job_{job['id']}",
                    use_container_width=True,
                ):
                    store.resume_job(job["id"], actor_role=current_chat.get("role", "general"))
                    st.rerun()

            idx = job.get("current_step_index", 0)
            if job["status"] in ("running", "paused") and idx < tot_cnt and api_key_ready and not no_gemini_mode:
                if st.button(
                    f"تنفيذ الخطوة {idx + 1}",
                    key=f"run_step_{job['id']}_{idx}",
                    use_container_width=True,
                ):
                    eng = _get_or_create_engine(model_name, current_chat["id"])
                    step_prompt = (
                        f"الهدف العام للمهمة طويلة الأمد: {job['goal']}\n"
                        f"الخطوة الحالية المطلوب تنفيذها: {job['steps'][idx]['title']}\n"
                        f"قدّم نتيجة واضحة ومباشرة لهذه الخطوة."
                    )
                    res = eng.ask_with_trace(
                        step_prompt,
                        mode=current_chat.get("mode", "تخطيط ومهام طويلة"),
                        role=current_chat.get("role", "general"),
                        context_note=continuity_store.build_agent_context(),
                    )
                    store.mark_step_result(
                        job["id"],
                        idx,
                        output=res["answer"],
                        actor_role=current_chat.get("role", "general"),
                    )
                    continuity_store.record_event(
                        "progress",
                        "Long-running task step produced an agent response",
                        "A step result was persisted. This is recorded as progress, not independent verification.",
                        status="planned",
                    )
                    st.rerun()


    st.markdown("#### ذاكرة المؤسسة والاستمرارية")
    with st.expander("لوحة الاستمرارية المؤسسية", expanded=False):
        strategy_items = continuity_store.list_strategy()
        continuity_events = continuity_store.list_events(limit=8)
        strategy_health = continuity_store.audit_strategy_health(stale_after_days=90)
        queue_jobs = background_queue.list_jobs(limit=20)
        queue_counts = {
            status: sum(1 for job in queue_jobs if job.get("status") == status)
            for status in ("queued", "running", "completed", "failed")
        }
        st.caption("حالة طابور التنفيذ الدائم — بيانات وصفية فقط")
        queue_cols = st.columns(4)
        for column, status, label in zip(
            queue_cols,
            ("queued", "running", "completed", "failed"),
            ("في الانتظار", "قيد التنفيذ", "مكتملة", "فاشلة"),
        ):
            column.metric(label, queue_counts[status])
        if queue_jobs:
            safe_queue_rows = [
                {
                    "المعرّف": job.get("id"),
                    "النوع": job.get("task_type"),
                    "الحالة": job.get("status"),
                    "المحاولات": f"{job.get('attempts', 0)}/{job.get('max_attempts', 0)}",
                    "آخر تحديث": job.get("updated_at"),
                }
                for job in queue_jobs
            ]
            st.dataframe(safe_queue_rows, use_container_width=True, hide_index=True)
        else:
            st.info("لا توجد مهام محفوظة في طابور التنفيذ بعد.")
        verified_count = sum(1 for item in continuity_events if item["status"] == "verified")
        planned_count = sum(1 for item in continuity_events if item["status"] == "planned")
        blocked_count = sum(1 for item in continuity_events if item["status"] == "blocked")
        metric_cols = st.columns(3)
        metric_cols[0].metric("موثق", verified_count)
        metric_cols[1].metric("مخطط", planned_count)
        metric_cols[2].metric("متعثر", blocked_count)

        health_cols = st.columns(3)
        health_cols[0].metric("عناصر الاستراتيجية", strategy_health["strategy_item_count"])
        health_cols[1].metric("تحتاج مراجعة حداثة", strategy_health["stale_count"])
        health_cols[2].metric("إشارات تعارض محتملة", strategy_health["potential_conflict_count"])
        if strategy_health["stale_items"]:
            with st.expander("عناصر قديمة تحتاج مراجعة"):
                for item in strategy_health["stale_items"][:10]:
                    st.caption(f"{item['title']} · آخر تحديث: {item['updated_at']}")
        if strategy_health["potential_conflicts"]:
            with st.expander("عناوين متكررة بمحتوى مختلف — إشارات وليست تعارضات مؤكدة"):
                for item in strategy_health["potential_conflicts"][:10]:
                    st.caption(f"{item['normalized_title']} · العناصر: {', '.join(item['item_ids'])}")
        if strategy_health["invalid_timestamp_count"]:
            st.warning(f"توجد {strategy_health['invalid_timestamp_count']} طوابع زمنية غير صالحة؛ يلزم فحصها.")

        st.caption("الأهداف والاستراتيجية النشطة")
        for item in strategy_items[:8]:
            status_label = {"active": "نشط", "planned": "مرشح / مخطط", "paused": "متوقف", "retired": "متقاعد"}.get(item["status"], item["status"])
            st.markdown(f"**{item['title']}**")
            st.caption(f"{status_label} · أولوية {item['priority']} · {item['content'][:220]}")

        st.divider()
        st.caption("آخر أحداث المؤسسة")
        if not continuity_events:
            st.info("لم تُسجل أحداث عمل بعد. الخطط الاستراتيجية لا تُحسب إنجازات.")
        for event in continuity_events:
            status_label = {"verified": "متحقق بالدليل", "planned": "مخطط", "blocked": "متعثر", "rejected": "مرفوض", "superseded": "مستبدل"}.get(event["status"], event["status"])
            st.markdown(f"**{event['title']}** · {status_label}")
            st.caption(f"{event['category']} · {event['created_at']} · {event['detail'][:220]}")
            if event.get("evidence"):
                st.caption(f"الدليل: {event['evidence']}")
            if event.get("evidence_type") or event.get("source_ref"):
                st.caption(
                    f"نوع الدليل: {event.get('evidence_type') or 'غير محدد'} · "
                    f"المصدر: {event.get('source_ref') or 'غير محدد'} · "
                    f"وقت التحقق: {event.get('verified_at') or 'غير موثق'}"
                )

        st.download_button(
            "تصدير ملخص تسليم المؤسسة",
            data=continuity_store.build_handoff(),
            file_name="geolink-institutional-handoff.md",
            mime="text/markdown",
            use_container_width=True,
        )

# --- منطقة المحادثة الرئيسية ---
st.header(current_chat.get("title", "محادثة جديدة"))
st.caption(
    f"الوكيل النشط: `{current_chat.get('role', 'general')}` | "
    f"الوضع: `{current_chat.get('mode', 'متكيف')}` | "
    f"النموذج: `{model_name}`"
)

if api_key_ready and not no_gemini_mode:
    _get_or_create_engine(model_name, current_chat["id"])

for m in current_chat.get("messages", []):
    with st.chat_message(m["role"]):
        st.markdown(m["content"])
        _render_images_from_message(m)
        _render_trace(m.get("trace") or [], m.get("evaluation"))

uploaded_file = st.file_uploader(
    "إرفاق ملف أو صورة للتحليل أو العرض الفوري",
    type=["csv", "json", "txt", "png", "jpg", "jpeg", "webp"],
    label_visibility="collapsed",
)

temp_file_path: str | None = None
uploaded_is_image = False
if uploaded_file is not None:
    tmp_dir = Path(tempfile.gettempdir()) / "geolink_uploads"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    saved_tmp = tmp_dir / uploaded_file.name
    saved_tmp.write_bytes(uploaded_file.getvalue())
    temp_file_path = str(saved_tmp)
    uploaded_is_image = saved_tmp.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
    st.caption(f"الملف المرفق جاهز: `{temp_file_path}`")
    if uploaded_is_image:
        st.image(temp_file_path, caption=f"معاينة الصورة المرفقة: {uploaded_file.name}")

background_mode = st.checkbox("إرسال الرسالة إلى العامل الخلفي لتنفيذها لاحقاً", value=False)
user_prompt = st.chat_input("اسأل GeoLink AI أو اطلب صورة أو أرفق ملفاً...")

if user_prompt:
    effective_prompt = user_prompt
    if temp_file_path:
        effective_prompt = f"{user_prompt}\n\n[ملف مرفق متاح للقراءة عبر الأدوات: {temp_file_path}]"

    user_msg = {"role": "user", "content": user_prompt}
    if temp_file_path and uploaded_is_image:
        user_msg["image_path"] = temp_file_path
        user_msg["image_caption"] = uploaded_file.name if uploaded_file else "صورة مرفقة"

    current_chat["messages"].append(user_msg)
    if current_chat.get("title") == "محادثة جديدة":
        current_chat["title"] = user_prompt[:36].strip() or "محادثة جديدة"
    store.save_chat(current_chat)

    with st.chat_message("user"):
        st.markdown(user_prompt)
        _render_images_from_message(user_msg)

    goal_command, _, goal_objective = user_prompt.strip().partition(" ")
    api_command_reply = handle_api_chat_command(user_prompt, api_integration)
    if api_command_reply is not None:
        if user_prompt.strip().lower().startswith("/openapi-preview"):
            # Rebuild the chat engine on the next turn so newly discovered contracts
            # can be rebound only through deployment-reviewed API configuration.
            st.session_state.pop("agent", None)
            st.session_state.pop("agent_chat_id", None)
        assistant_msg = {"role": "assistant", "content": api_command_reply}
        with st.chat_message("assistant"):
            st.markdown(api_command_reply)
        current_chat["messages"].append(assistant_msg)
        store.save_chat(current_chat)
    elif goal_command.lower() == "/goal":
        if not goal_objective.strip():
            answer = "اكتب الهدف بعد الأمر /goal."
        elif temp_file_path:
            answer = "لم أرسل الهدف: المرفق المحلي غير متاح لخدمة التخطيط السحابي بأمان."
        else:
            try:
                queued = submit_background_goal(
                    background_queue,
                    goal_objective.strip(),
                    chat_id=current_chat["id"],
                    mode=current_chat.get("mode", "متكيف"),
                    role=current_chat.get("role", "general"),
                )
                job = queued["job"]
                payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
                goal_id = payload.get("goal_id", "قيد التسجيل")
                answer = (
                    f"أُرسل الهدف إلى طابور التخطيط السحابي. معرّف الطلب: "
                    f"`{job['id']}`، ومعرّف الهدف: `{goal_id}`. "
                    "سيُقسّمه المخطط إلى خطوات مترابطة في دورة الجدولة القادمة؛ "
                    "وهذا تأكيد تسجيل وليس تأكيد اكتمال."
                )
            except Exception as exc:
                answer = f"تعذر إرسال الهدف إلى المخطط السحابي ({type(exc).__name__}). تحقق من إعداد PostgreSQL المشترك."
        assistant_msg = {"role": "assistant", "content": answer}
        with st.chat_message("assistant"):
            st.markdown(answer)
        current_chat["messages"].append(assistant_msg)
        store.save_chat(current_chat)
    elif background_mode:
        if temp_file_path:
            answer = "لم تُرسل المهمة: المرفقات المحلية غير متاحة للعامل الخلفي بعد. أزل المرفق أو استخدم المعالجة الفورية."
            assistant_msg = {"role": "assistant", "content": answer}
        else:
            try:
                queued = submit_background_task(
                    background_queue,
                    user_prompt,
                    mode=current_chat.get("mode", "متكيف"),
                    role=current_chat.get("role", "general"),
                )
                job = queued["job"]
                answer = "تم تسجيل طلبك في طابور التنفيذ الخلفي. معرّف المهمة: `" + job["id"] + "`. هذه رسالة تأكيد تسجيل فقط؛ ستظهر النتيجة عند تحديث حالة المهام بعد أن يعالجها العامل."
                assistant_msg = {"role": "assistant", "content": answer}
            except Exception as exc:
                answer = f"تعذر تسجيل المهمة الخلفية ({type(exc).__name__})."
                assistant_msg = {"role": "assistant", "content": answer}
        with st.chat_message("assistant"):
            st.markdown(answer)
        current_chat["messages"].append(assistant_msg)
        store.save_chat(current_chat)
    elif no_gemini_mode:
        with st.chat_message("assistant"):
            answer, trace, gen_img = _run_no_gemini_mode(user_prompt, temp_file_path)
            assistant_msg = {"role": "assistant", "content": answer, "trace": trace}
            if gen_img:
                assistant_msg["image_path"] = gen_img
                assistant_msg["image_caption"] = "الصورة المولّدة"
            st.markdown(answer)
            _render_images_from_message(assistant_msg)
            _render_trace(trace)
        current_chat["messages"].append(assistant_msg)
        store.save_chat(current_chat)
    elif not api_key_ready:
        err = "يرجى ضبط متغير البيئة `GEMINI_API_KEY` أو اختيار **بدون Gemini (وضع محلي)**."
        with st.chat_message("assistant"):
            st.error(err)
        current_chat["messages"].append({"role": "assistant", "content": err})
        store.save_chat(current_chat)
    else:
        with st.chat_message("assistant"):
            with st.spinner("يفكّر الوكيل وينفّذ الأدوات..."):
                out = st.session_state.agent.ask_with_trace(
                    effective_prompt,
                    mode=current_chat.get("mode", "متكيف"),
                    role=current_chat.get("role", "general"),
                    context_note=continuity_store.build_agent_context(),
                )

            answer = out["answer"]
            trace = out["trace"]
            evaluation = out.get("evaluation")
            assistant_msg = {
                "role": "assistant",
                "content": answer,
                "trace": trace,
                "evaluation": evaluation,
            }
            st.markdown(answer)
            _render_images_from_message(assistant_msg)
            _render_trace(trace, evaluation)

        current_chat["messages"].append(assistant_msg)
        store.save_chat(current_chat)
        continuity_store.record_event(
            "progress",
            "Interactive agent response persisted",
            "The assistant response and trace were saved to chat history. This is progress, not independent verification.",
            status="planned",
        )
