import json
import os
import tempfile
import time
from pathlib import Path
import streamlit as st

from agent_engine import GeoLinkAgentEngine
from background_task_service import recent_background_jobs, submit_background_task
from evolution_manager import EvolutionManager
from governance import GovernanceManager
from agent_tool_catalog import build_agent_tool_runtime
from tool_audit_backend_factory import create_tool_audit_store
from approval_backend_factory import create_approval_store
from approval_service import AuthenticatedApprovalService
from approval_identity import agent_actor_id, approval_principal_from_session, verify_admin_token
from upload_safety import safe_upload_destination, validate_upload_size
from agent_gateway_factory import available_agent_models, create_agent_gateway, LOCAL_MODEL_LABEL
from skill_registry import AGENT_ROLES, SkillRegistry
from task_and_chat_manager import WorkspaceStore
from tools import read_tabular_or_json_file
from queue_backend_factory import create_queue_from_environment
from institutional_continuity import InstitutionalContinuity
from conversation_router import classify_request, parse_chat_command
from provider_registry import ProviderRegistry
from conversation_model_router import ConversationModelRouter
from usage_ledger import UsageLedger
from api_integration_engine import ApiIntegrationEngine, OpenAPIDiscoveryError

ROLE_LABELS = {
    "general": "عام / منسّق (general)",
    "coder": "البرمجة والهندسة (coder)",
    "researcher": "البحث والتحليل (researcher)",
    "ui_builder": "الواجهات والمواقع (ui_builder)",
    "tester": "الاختبار وضمان الجودة (tester)",
}

TEAM_ROLES_DEFAULT = ["researcher", "coder", "ui_builder", "tester"]
MODEL_OPTIONS = [LOCAL_MODEL_LABEL]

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
provider_registry = ProviderRegistry()
MODEL_OPTIONS = available_agent_models(os.environ, provider_registry)
usage_ledger = UsageLedger(os.getenv("GEOLINK_USAGE_DB_PATH", "workspace_data/geolink_usage.sqlite3"))
conversation_model_router = ConversationModelRouter(registry=provider_registry, usage_ledger=usage_ledger)
api_integration = ApiIntegrationEngine(registry_path="workspace_data/api_tool_contracts.json")
registry = SkillRegistry(
    skills_dir="custom_skills",
    registry_file="workspace_data/skills_registry.json",
    governance=governance,
)
evolution = EvolutionManager(registry=registry, governance=governance)
background_queue = create_queue_from_environment(database_path=os.getenv("GEOLINK_DB_PATH", "data/geolink_jobs.sqlite3"))
continuity_store = InstitutionalContinuity(os.getenv("GEOLINK_CONTINUITY_DB", "state/institutional_continuity.sqlite3"))

# Only reviewed, bounded, non-billing tools are exposed to agent turns.
# Database, arbitrary REST, and image-generation connectors remain unavailable
# until their secret, SSRF, approval, and budget adapters are reviewed.
approval_store = create_approval_store(os.environ)
approval_service = AuthenticatedApprovalService(
    approval_store,
    principal_provider=lambda: approval_principal_from_session(
        st.session_state, os.getenv("GEOLINK_ADMIN_ID", "")
    ),
)
tool_registry, tool_execution_engine, base_tools = build_agent_tool_runtime(
    audit_store=create_tool_audit_store(os.environ),
    approval_store=approval_store,
)
api_key_ready = False  # Paid Gemini inference stays locked until an enforceable budget guard exists.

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
        gateway = create_agent_gateway(model, environ=os.environ, registry=provider_registry)
        st.session_state.agent = GeoLinkAgentEngine(
            gateway=gateway,
            tools=base_tools,
            skill_registry=registry,
            governance=governance,
            tool_execution_engine=tool_execution_engine,
            tool_actor_id=agent_actor_id(chat_id),
            max_turns=8,
        )
        st.session_state.agent_chat_id = chat_id
        st.session_state.agent_model = model
        # Refresh institutional handoff only when a new chat/model engine is created.
        # The handoff is untrusted context and never grants permissions.
        st.session_state.agent_continuity_context = continuity_store.build_agent_context()
    return st.session_state.agent


def _admin_session_active() -> bool:
    return approval_principal_from_session(
        st.session_state, os.getenv("GEOLINK_ADMIN_ID", "")
    ).get("authenticated") is True


def _authenticate_admin_token() -> None:
    supplied = st.session_state.get("geolink_admin_token_input", "")
    expected = os.getenv("GEOLINK_ADMIN_TOKEN", "")
    authenticated = verify_admin_token(supplied, expected)
    st.session_state["geolink_admin_authenticated"] = authenticated
    if authenticated:
        st.session_state["geolink_admin_authenticated_at"] = time.time()
    else:
        st.session_state.pop("geolink_admin_authenticated_at", None)
    # Do not retain the bearer secret in Streamlit session state after comparison.
    st.session_state.pop("geolink_admin_token_input", None)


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
        "أو طلب توليد صورة، أو اختيار نموذج Gemini من إعدادات المحادثة للتفكير والحوار الكامل.",
        trace,
        None,
    )


# --- الشريط الجانبي: محادثات فقط ---
with st.sidebar:
    st.markdown("### ✦ GeoLink AI")
    if st.button("✎ محادثة جديدة", use_container_width=True):
        fresh = store.create_chat(title="محادثة جديدة", mode=current_chat.get("mode", "متكيف"))
        fresh["role"] = current_chat.get("role", "general")
        store.save_chat(fresh)
        st.session_state.active_chat_id = fresh["id"]
        st.session_state.pop("agent", None)
        st.rerun()
    st.markdown("---")
    st.markdown("#### المحادثات")
    for chat in store.list_chats():
        left, right = st.columns([5, 1])
        if left.button(chat["title"], key=f"open_{chat['id']}", use_container_width=True):
            st.session_state.active_chat_id = chat["id"]
            st.session_state.pop("agent", None)
            st.rerun()
        if right.button("×", key=f"delete_{chat['id']}"):
            store.delete_chat(chat["id"], actor_role=current_chat.get("role", "general"))
            if st.session_state.active_chat_id == chat["id"]:
                st.session_state.pop("active_chat_id", None)
                st.session_state.pop("agent", None)
            st.rerun()

if st.session_state.get("conversation_model") not in MODEL_OPTIONS:
    st.session_state["conversation_model"] = MODEL_OPTIONS[0]

with st.expander("إعدادات المحادثة", expanded=False):
    model_name = st.selectbox("النموذج", options=MODEL_OPTIONS, index=0, key="conversation_model")
    modes = ["متكيف", "تحليل أعمق", "برمجة ومهام معقدة", "تخطيط ومهام طويلة"]
    selected_mode = st.selectbox("أسلوب العمل", options=modes,
        index=modes.index(current_chat["mode"]) if current_chat.get("mode") in modes else 0)
    if selected_mode != current_chat.get("mode"):
        current_chat["mode"] = selected_mode
        store.save_chat(current_chat)
    selected_role = st.selectbox("تخصص الوكيل الافتراضي", options=list(AGENT_ROLES),
        format_func=lambda role: ROLE_LABELS.get(role, role),
        index=list(AGENT_ROLES).index(current_chat.get("role", "general")))
    if selected_role != current_chat.get("role"):
        current_chat["role"] = selected_role
        store.save_chat(current_chat)
    show_trace = st.toggle("إظهار تفاصيل التنفيذ", value=False)
    configured_admin_token = os.getenv("GEOLINK_ADMIN_TOKEN", "")
    if len(configured_admin_token) >= 32 and os.getenv("GEOLINK_ADMIN_ID", "").strip():
        st.text_input(
            "رمز مسؤول الموافقات",
            type="password",
            key="geolink_admin_token_input",
            on_change=_authenticate_admin_token,
            help="يُتحقق من الرمز على الخادم ولا يُحفظ بعد المقارنة.",
        )
        if _admin_session_active():
            st.caption("جلسة مسؤول موثّقة؛ يمكنك مراجعة الموافقات واتخاذ القرار.")
            if st.button("إنهاء جلسة المسؤول", key="geolink_admin_logout"):
                st.session_state["geolink_admin_authenticated"] = False
                st.session_state.pop("geolink_admin_authenticated_at", None)
                st.rerun()
        else:
            st.caption("إدارة الموافقات معطلة لهذه الجلسة حتى التحقق من رمز المسؤول.")
    else:
        st.caption("مراجعة الموافقات معطلة: يلزم GEOLINK_ADMIN_ID ورمز GEOLINK_ADMIN_TOKEN بطول 32 محرفاً على الأقل.")

no_gemini_mode = model_name.startswith("بدون Gemini")
if no_gemini_mode:
    st.caption("الوضع المحلي نشط؛ لا يتم استدعاء نموذج خارجي.")
elif model_name.startswith("OpenRouter مجاني — "):
    st.caption("تم اختيار مسار OpenRouter المجاني المصرح به؛ لا يُسمح بالتحويل التلقائي إلى مزود مدفوع.")
elif api_key_ready:
    st.caption("بوابة النموذج متاحة.")
else:
    st.warning("الاستدلال المدفوع مغلق افتراضياً؛ لا تظهر إلا المسارات المجانية المصرح بها من إعدادات الخادم.")

def _command_reply(command: str, payload: str) -> tuple[str, list]:
    trace: list = []
    if command == "capabilities":
        providers = provider_registry.list_capabilities()
        provider_lines = []
        for item in providers:
            configured = provider_registry.is_configured(item.provider_id)
            if item.billing_mode == "paid":
                state = "مقفل مالياً" if configured else "غير مهيأ ومقفل مالياً"
            elif item.billing_mode == "free_only":
                state = "يتطلب اختيار نموذج مجاني وموافقة" if configured else "غير مهيأ"
            else:
                state = "محلي/متاح" if configured else "غير متاح"
            provider_lines.append(f"- {item.provider_id}: {state}")
        tool_names = [
            getattr(item, "__name__", type(item).__name__) for item in base_tools
        ]
        api_items = api_integration.registry.list_tools()
        skill_items = registry.list_skills()
        jobs = background_queue.list_jobs(limit=100)
        job_counts = {
            state: sum(1 for job in jobs if job.get("status") == state)
            for state in ("queued", "running", "completed", "failed")
        }
        sections = [
            "منظومة GeoLink المتاحة من مربع المحادثة:",
            "النماذج ومزودوها:\n" + "\n".join(provider_lines),
            "الأدوات الأساسية:\n" + (", ".join(tool_names) if tool_names else "لا توجد أدوات مسجلة"),
            f"عقود API المكتشفة: {len(api_items)} (توصيف فقط؛ لا تنفيذ حي حتى بناء موصل آمن)",
            f"مهارات المؤسسة: {len(skill_items)} · أدوار الوكلاء: {', '.join(AGENT_ROLES)}",
            f"الطابور: انتظار {job_counts['queued']} · تنفيذ {job_counts['running']} · مكتمل {job_counts['completed']} · فشل {job_counts['failed']}",
            "للتنفيذ: اكتب هدفك مباشرة؛ أو استخدم /team و/background و/ask-once حسب نوع المهمة والموافقة المطلوبة."
        ]
        return ("\n\n".join(sections), trace)
    if command == "help":
        return ("كل القدرات تُدار من مربع المحادثة. اكتب /capabilities لعرض حالة المنظومة. الأوامر:\n"
            "/status حالة المؤسسة والطابور\n/providers حالة مزودي النماذج دون كشف المفاتيح\n/tools قائمة الأدوات المتاحة\n/usage سجل استخدام النماذج والتكلفة المعروفة\n/api-tools عمليات API المسجلة\n/openapi-preview || مواصفة OpenAPI JSON\n/jobs المهام الخلفية\n/skills المهارات\n"
            "/approvals الموافقات المعلقة\n/approve-tool ID اعتماد طلب أداة\n/reject-tool ID رفض طلب أداة\n/audit سجل التدقيق\n/strategy الأهداف الاستراتيجية\n/sandbox المهارات قيد الاختبار\n/handoff تصدير ملخص تسليم المؤسسة\n"
            "/team الهدف تشغيل فريق الوكلاء\n/background الهدف تنفيذ خلفي\n"
            "/long الهدف || خطوة 1 || خطوة 2 إنشاء مهمة متعددة الخطوات\n"
            "/run-job المعرّف تنفيذ الخطوة التالية\n/resume-job المعرّف استئناف المهمة\n/ask-once مزود [نموذج] || الطلب — طلب واحد بموافقة صريحة", trace)
    if command == "ask-once":
        if "||" not in payload:
            return ("الصيغة: /ask-once gemini || اكتب طلبك\n"
                "أو: /ask-once openrouter meta-llama/llama-3.3-70b-instruct:free || اكتب طلبك", trace)
        target, prompt = [part.strip() for part in payload.split("||", 1)]
        fields = target.split()
        if not fields or not prompt:
            return ("يجب تحديد المزود والطلب. الصيغة: /ask-once المزود [النموذج] || الطلب", trace)
        provider = fields[0].lower()
        model = " ".join(fields[1:]) or None
        result = conversation_model_router.generate_once(
            provider=provider,
            model_name=model,
            prompt=prompt,
            explicitly_approved=True,
        )
        if not result.get("ok"):
            return (f"لم يُرسل أي طلب غير مصرح به أو غير صالح إلى المزود: {result.get('error')}", trace)
        details = f"المزود: {result.get('provider')} · النموذج: {result.get('model') or 'الافتراضي'}"
        if result.get("is_mock"):
            details += " · وضع محاكاة محلي؛ لم يحدث استدلال خارجي"
        if result.get("notice"):
            details += f"\n{result['notice']}"
        return (f"{result['text']}\n\n— {details}", trace)
    if command == "api-tools":
        tools = api_integration.registry.list_tools()
        if not tools:
            return ("لا توجد عمليات OpenAPI مسجلة. استخدم /openapi-preview || ألصق مواصفة JSON.", trace)
        return ("عقود API المسجلة (غير قابلة للتنفيذ حتى بناء موصل حي ومراجعته):\n" +
            "\n".join([f"- {item.get('name')} · {item.get('permission')} · "
            f"موافقة مطلوبة: {bool(item.get('requires_approval'))}"
            for item in tools[:100]]), trace)
    if command == "openapi-preview":
        try:
            document = json.loads(payload.split("||", 1)[-1].strip())
            report = api_integration.preview_and_register(document)
        except (json.JSONDecodeError, OpenAPIDiscoveryError, TypeError, ValueError) as exc:
            return (f"رُفضت مواصفة OpenAPI: {type(exc).__name__}: {str(exc)[:240]}", trace)
        return (f"اكتشاف OpenAPI ناجح: {report['operation_count']} عملية، "
            f"الإصدار {report['openapi_version']}.\n"
            f"الأدوات: {', '.join(report['registered_tools'])}\n"
            f"{report['notice']}", trace)
    if command == "usage":
        summary = usage_ledger.summary()
        return (f"سجل استخدام النماذج:\n- إجمالي الطلبات: {summary.get('calls', 0)}"
            f"\n- الطلبات الخارجية: {summary.get('live_calls', 0)}"
            f"\n- المحاكاة المحلية: {summary.get('mock_calls', 0)}"
            f"\n- رموز الإدخال: {summary.get('input_tokens') if summary.get('input_tokens') is not None else 'غير متاح'}"
            f"\n- رموز الإخراج: {summary.get('output_tokens') if summary.get('output_tokens') is not None else 'غير متاح'}"
            f"\n- التكلفة: {summary.get('known_estimated_cost') if summary.get('known_estimated_cost') is not None else 'غير معروفة؛ لا توجد أسعار موثقة'}", trace)
    if command == "tools":
        entries = []
        for tool in base_tools:
            name = getattr(tool, "__name__", type(tool).__name__)
            description = (getattr(tool, "__doc__", "") or "").strip().splitlines()
            summary = description[0][:180] if description else "أداة مسجلة"
            entries.append(f"- `{name}`: {summary}")
        return ("الأدوات المتاحة داخل محادثة GeoLink:\n" + "\n".join(entries), trace)
    if command == "providers":
        items = provider_registry.list_capabilities()
        lines = ["حالة سجل مزودي النماذج (التوفر لا يعني اختبار الاتصال):"]
        for item in items:
            configured = provider_registry.is_configured(item.provider_id)
            billing = {"none": "محلي/بلا فوترة", "paid": "مدفوع ومقفل حتى وجود سقف إنفاق قابل للفرض", "free_only": "نموذج مجاني محدد ويتطلب موافقة صريحة"}[item.billing_mode]
            lines.append(f"- {item.provider_id}: {'مهيأ' if configured else 'غير مهيأ'} · {billing} · النقل: {item.transport}")
        return ("\n".join(lines), trace)
    if command == "status":
        health = continuity_store.audit_strategy_health(stale_after_days=90)
        jobs = background_queue.list_jobs(limit=100)
        counts = {s: sum(1 for j in jobs if j.get("status") == s)
                  for s in ("queued", "running", "completed", "failed")}
        return (f"حالة GeoLink\n- انتظار: {counts['queued']}\n- تنفيذ: {counts['running']}\n"
            f"- مكتملة: {counts['completed']}\n- فاشلة: {counts['failed']}\n"
            f"- عناصر استراتيجية: {health['strategy_item_count']}\n"
            f"- عناصر قديمة للمراجعة: {health['stale_count']}", trace)
    if command == "jobs":
        jobs = recent_background_jobs(background_queue, limit=12)
        if not jobs:
            return ("لا توجد مهام خلفية مسجلة.", trace)
        return ("\n".join([f"- {j.get('id')} · {j.get('status')} · "
            f"{j.get('objective') or 'بدون وصف'}" for j in jobs]), trace)
    if command == "skills":
        skills = registry.list_skills()
        if not skills:
            return ("لا توجد مهارات مسجلة حالياً.", trace)
        return ("\n".join([f"- {s.get('name')} · "
            f"{'موثقة' if s.get('verified') else 'بحاجة للتحقق'} · "
            f"{', '.join(s.get('roles', []))}" for s in skills[:40]]), trace)
    if command == "approvals":
        if not _admin_session_active():
            return ("عرض طلبات الموافقة يتطلب جلسة مسؤول موثّقة من إعدادات المحادثة.", trace)
        tool_items = approval_service.list_requests(status="pending", limit=30)
        skill_items = registry.list_skill_approval_requests(status="pending")
        lines = [
            f"- أداة: {i.get('tool_name')} · الدور: {i.get('actor_role')} · "
            f"الطلب: {i.get('request_id')} · ينتهي: {int(i.get('expires_at', 0))}"
            for i in tool_items
        ]
        lines.extend(
            f"- مهارة: {i.get('actor_role')} · الطلب: {i.get('request_id')}"
            for i in skill_items[:20]
        )
        return ("طلبات الموافقة المعلقة:\n" + ("\n".join(lines) if lines else "لا توجد طلبات معلقة."), trace)
    if command in {"approve-tool", "reject-tool"}:
        if st.session_state.get("geolink_admin_authenticated") is not True:
            return ("رُفض القرار: يلزم رمز مسؤول صحيح وجلسة موثّقة.", trace)
        request_id = payload.strip()
        if not request_id or len(request_id) > 128 or any(ch.isspace() for ch in request_id):
            return (f"الصيغة: /{command} معرّف_الطلب", trace)
        decision = "approve" if command == "approve-tool" else "reject"
        result = approval_service.decide(
            request_id, decision=decision, reason="Authenticated decision from unified chat",
        )
        if result.get("ok"):
            return (f"تم تسجيل القرار {decision} للطلب {request_id}. لا ينفذ الإجراء إلا عند إعادة المحاولة المطابقة، وتُستهلك الموافقة مرة واحدة.", trace)
        return (f"لم يُقبل القرار: {result.get('status', 'unknown')}؛ لم يُنفذ الإجراء.", trace)
    if command == "audit":
        items = governance.list_audit_events(limit=20)
        tool_items = tool_execution_engine.list_audit_events(limit=20)
        governance_lines = [
            f"- {e.get('status')} · {e.get('actor_role')} · "
            f"{e.get('action')} · {e.get('target', '-')}"
            for e in items
        ]
        tool_lines = [
            f"- {e.get('status')} · {e.get('actor_role')} · {e.get('tool')}"
            for e in tool_items
        ]
        if not governance_lines and not tool_lines:
            return ("سجل التدقيق فارغ حالياً.", trace)
        return (
            "سجل الحوكمة:\n" + ("\n".join(governance_lines) or "لا توجد أحداث.") +
            "\n\nسجل تنفيذ الأدوات:\n" + ("\n".join(tool_lines) or "لا توجد أحداث."),
            trace,
        )
    if command == "sandbox":
        staged = registry.list_staged_skills()
        if not staged:
            return ("لا توجد مهارات في بيئة الاختبار المعزولة.", trace)
        return ("مهارات Sandbox:\n" + "\n".join([
            f"- {item.get('name')} · اجتازت الاختبار: {bool(item.get('sandbox_passed'))} · "
            f"طلب الموافقة: {item.get('approval_request_id') or 'لا يوجد'}"
            for item in staged[:30]
        ]), trace)
    if command == "handoff":
        return (continuity_store.build_handoff(), trace)
    if command == "propose-skill":
        parts = payload.split("||", 3)
        if len(parts) != 4 or not all(part.strip() for part in parts):
            return ("الصيغة: /propose-skill الاسم || اسم_الدالة || وصف المهارة || كود Python", trace)
        skill_name, func_name, description, python_code = [part.strip() for part in parts]
        result = evolution.propose_and_sandbox_skill(
            skill_name=skill_name,
            func_name=func_name,
            python_code=python_code,
            roles=[current_chat.get("role", "coder"), "tester"],
            description=description,
            rationale=description,
            actor_role=current_chat.get("role", "coder"),
        )
        proposal = result.get("proposal") or result.get("staged_skill") or {}
        if result.get("ok") and proposal.get("sandbox_passed"):
            approval_id = proposal.get("approval_id") or "طلب محفوظ في سجل الموافقات"
            return (f"اجتازت المهارة {skill_name} بيئة الاختبار. طلب المراجعة البشرية: {approval_id}. لم تُعتمد أو تُفعّل تلقائياً.", trace)
        return (f"لم تجتز المهارة الاختبار أو لم تُسجّل: {result.get('error') or proposal.get('error') or 'راجع تفاصيل السجل عبر /sandbox' }", trace)
    if command == "promote-skill":
        if not payload.strip():
            return ("أرسل اسم المهارة بعد /promote-skill.", trace)
        result = registry.promote_staged_skill(
            payload.strip(),
            actor_role=current_chat.get("role", "coder"),
            require_human_approval=True,
        )
        if result.get("ok"):
            return (f"تمت ترقية المهارة {payload.strip()} بعد تحقق مسار الموافقة.", trace)
        request = result.get("approval_request") or {}
        request_id = request.get("request_id") or result.get("approval_request_id") or result.get("request_id")
        if request_id:
            return (f"المهارة اجتازت الاختبار، وأُنشئ طلب موافقة بشرية {request_id}. لم تُفعّل بعد.", trace)
        return (result.get("error") or "تعذرت ترقية المهارة.", trace)
    if command == "strategy":
        items = continuity_store.list_strategy()
        return ("\n".join([f"- {i.get('title')} · {i.get('status')} · "
            f"أولوية {i.get('priority')}" for i in items[:20]]) or
            "لا توجد عناصر استراتيجية محفوظة.", trace)
    if command == "long":
        parts = [p.strip() for p in payload.split("||") if p.strip()]
        if len(parts) < 3:
            return ("الصيغة: /long الهدف العام || الخطوة الأولى || الخطوة الثانية", trace)
        job = store.create_long_job(parts[0], parts[1:],
            actor_role=current_chat.get("role", "general"))
        return (f"تم حفظ المهمة متعددة الخطوات. المعرّف: {job.get('id', 'تم الحفظ')}. "
            "استخدم /run-job متبوعاً بالمعرّف لتنفيذ الخطوة التالية.", trace)
    if command == "resume-job":
        if not payload.strip():
            return ("أرسل معرّف المهمة بعد /resume-job.", trace)
        resumed = store.resume_job(payload.strip(), actor_role=current_chat.get("role", "general"))
        if not resumed:
            return ("لم أعثر على المهمة بهذا المعرّف.", trace)
        return (f"تم استئناف المهمة {payload.strip()} من أول خطوة غير مكتملة.", trace)
    if command == "run-job":
        job = next((j for j in store.list_jobs() if j.get("id") == payload.strip()), None)
        if not job:
            return ("لم أعثر على المهمة بهذا المعرّف.", trace)
        index = int(job.get("current_step_index", 0))
        steps = job.get("steps") or []
        if job.get("status") == "completed" or index >= len(steps):
            return ("المهمة مكتملة أو لا توجد خطوة تالية.", trace)
        if no_gemini_mode or not api_key_ready:
            return ("تنفيذ الخطوة يحتاج نموذجاً متصلاً؛ لم يتم استدعاء أي مزود.", trace)
        engine = _get_or_create_engine(model_name, current_chat["id"])
        prompt = (f"الهدف العام: {job['goal']}\nالخطوة الحالية: {steps[index]['title']}\n"
            "نفّذ هذه الخطوة فقط، وميّز النتائج المتحققة عن غير المتحققة.")
        result = engine.ask_with_trace(prompt, mode=current_chat.get("mode", "تخطيط ومهام طويلة"),
            role=current_chat.get("role", "general"),
            context_note=continuity_store.build_agent_context())
        store.mark_step_result(job["id"], index, output=result["answer"],
            actor_role=current_chat.get("role", "general"))
        continuity_store.record_event("progress", "Long-running task step executed in conversation",
            "Step output persisted; this is progress, not independent verification.", status="planned")
        return (result["answer"], result.get("trace") or [])
    return ("الأمر غير معروف. اكتب /help لعرض الأوامر.", trace)

st.header(current_chat.get("title", "محادثة جديدة"))
st.caption("محادثة موحدة · يوجّه GeoLink الطلب داخلياً إلى الوكيل أو الفريق أو التنفيذ الخلفي")
for message in current_chat.get("messages", []):
    with st.chat_message(message["role"]):
        st.markdown(message["content"])
        _render_images_from_message(message)
        _render_trace(message.get("trace") or [], message.get("evaluation"))

uploaded_file = st.file_uploader("إرفاق ملف أو صورة", type=["csv", "json", "txt", "png", "jpg", "jpeg", "webp"],
    label_visibility="collapsed")
temp_file_path: str | None = None
uploaded_is_image = False
if uploaded_file is not None:
    tmp_dir = Path(tempfile.gettempdir()) / "geolink_uploads"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        validate_upload_size(uploaded_file.size)
        saved_tmp = safe_upload_destination(uploaded_file.name, tmp_dir)
    except ValueError as exc:
        st.error(f"لم يتم حفظ المرفق: {str(exc)}")
    else:
        saved_tmp.write_bytes(uploaded_file.getvalue())
        temp_file_path = str(saved_tmp)
        uploaded_is_image = saved_tmp.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
    if uploaded_is_image:
        st.image(temp_file_path, caption=f"معاينة: {uploaded_file.name}")
    else:
        st.caption(f"المرفق جاهز: {uploaded_file.name}")

user_prompt = st.chat_input("اكتب هدفك أو سؤالك؛ GeoLink يختار القدرات المناسبة تلقائياً...")
if user_prompt:
    effective_prompt = user_prompt
    if temp_file_path:
        effective_prompt += f"\n\n[ملف مرفق متاح للقراءة عبر الأدوات: {temp_file_path}]"
    user_message = {"role": "user", "content": user_prompt}
    if temp_file_path and uploaded_is_image:
        user_message["image_path"] = temp_file_path
        user_message["image_caption"] = uploaded_file.name
    current_chat["messages"].append(user_message)
    if current_chat.get("title") == "محادثة جديدة":
        current_chat["title"] = user_prompt[:36].strip() or "محادثة جديدة"
    store.save_chat(current_chat)
    with st.chat_message("user"):
        st.markdown(user_prompt)
        _render_images_from_message(user_message)

    decision = classify_request(user_prompt)
    command_data = parse_chat_command(user_prompt)
    answer, trace, evaluation, image_path = "", [], None, None
    with st.chat_message("assistant"):
        if decision.lane == "command" and command_data:
            command, payload = command_data
            if command in {"team", "background"}:
                if not payload:
                    answer = f"أرسل الهدف بعد /{command}."
                elif command == "team":
                    if no_gemini_mode or not api_key_ready:
                        answer = "تشغيل فريق الوكلاء يحتاج نموذجاً متصلاً؛ لم يتم استدعاء أي مزود."
                    else:
                        engine = _get_or_create_engine(model_name, current_chat["id"])
                        result = engine.run_team_workflow(goal=payload, roles_order=TEAM_ROLES_DEFAULT,
                            mode=current_chat.get("mode", "تخطيط ومهام طويلة"))
                        answer, trace = result.get("answer", "انتهى تشغيل الفريق."), result.get("trace") or []
                else:
                    try:
                        queued = submit_background_task(background_queue, payload,
                            mode=current_chat.get("mode", "متكيف"),
                            role=current_chat.get("role", "general"))
                        job = queued["job"]
                        answer = f"سُجلت المهمة في الطابور. المعرّف: {job['id']}. هذا تأكيد تسجيل فقط."
                    except Exception as exc:
                        answer = f"تعذر تسجيل المهمة الخلفية ({type(exc).__name__})."
            else:
                answer, trace = _command_reply(command, payload)
        elif decision.lane == "team":
            if no_gemini_mode or not api_key_ready:
                answer = "طلبت فريق الوكلاء، لكن لا يوجد نموذج متصل. لم يتم استدعاء أي مزود."
            else:
                engine = _get_or_create_engine(model_name, current_chat["id"])
                result = engine.run_team_workflow(goal=effective_prompt, roles_order=TEAM_ROLES_DEFAULT,
                    mode=current_chat.get("mode", "تخطيط ومهام طويلة"))
                answer, trace = result.get("answer", "انتهى تشغيل الفريق."), result.get("trace") or []
        elif decision.lane == "background":
            if temp_file_path:
                answer = "لم أرسل المهمة للخلفية لأن المرفق المحلي غير متاح للعامل الخلفي بأمان."
            else:
                try:
                    queued = submit_background_task(background_queue, user_prompt,
                        mode=current_chat.get("mode", "متكيف"),
                        role=current_chat.get("role", "general"))
                    job = queued["job"]
                    answer = f"سُجلت المهمة في الطابور. المعرّف: {job['id']}. هذا تأكيد تسجيل لا اكتمال."
                except Exception as exc:
                    answer = f"تعذر تسجيل المهمة الخلفية ({type(exc).__name__})."
        elif no_gemini_mode:
            answer, trace, image_path = _run_no_gemini_mode(user_prompt, temp_file_path)
        elif not api_key_ready:
            answer = "الاستدلال الخارجي المدفوع مقفل افتراضياً لحماية الميزانية؛ لم يتم استدعاء أي مزود. يمكنك استخدام الوضع المحلي والأوامر والأدوات غير المدفوعة."
        else:
            engine = _get_or_create_engine(model_name, current_chat["id"])
            with st.spinner("ينسّق GeoLink الطلب وينفّذ الأدوات المناسبة..."):
                result = engine.ask_with_trace(effective_prompt,
                    mode=current_chat.get("mode", "متكيف"),
                    role=current_chat.get("role", "general"),
                    context_note=continuity_store.build_agent_context())
            answer, trace, evaluation = result["answer"], result.get("trace") or [], result.get("evaluation")
        st.markdown(answer)
        assistant_message = {"role": "assistant", "content": answer, "trace": trace, "evaluation": evaluation}
        if image_path:
            assistant_message["image_path"] = image_path
            assistant_message["image_caption"] = "صورة"
        _render_images_from_message(assistant_message)
        _render_trace(trace, evaluation)
    current_chat["messages"].append(assistant_message)
    store.save_chat(current_chat)
    continuity_store.record_event("conversation", "Request routed through unified conversation interface",
        f"Selected lane: {decision.lane}; reason: {decision.reason}.", status="planned")

with st.expander("ملخص العمل الحالي", expanded=False):
    try:
        jobs = recent_background_jobs(background_queue, limit=5)
        if not jobs:
            st.caption("لا توجد مهام خلفية حديثة.")
        for job in jobs:
            st.write(f"{job.get('status')} · {job.get('objective') or job.get('id')} · {job.get('id')}")
        pending = registry.list_skill_approval_requests(status="pending")
        st.caption(f"طلبات الموافقة المعلقة: {len(pending)}")
        st.caption(f"المهام متعددة الخطوات المحفوظة: {len(store.list_jobs()[:5])}")
    except Exception as exc:
        st.caption(f"تعذر تحميل ملخص الحالة ({type(exc).__name__}).")
