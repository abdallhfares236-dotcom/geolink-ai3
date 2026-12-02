from __future__ import annotations

import json
import os
from typing import Any
import urllib.error
import urllib.request

import streamlit as st

from geolink_command_interface import CommanderConsole

st.set_page_config(
    page_title="GeoLink AI | غرفة القيادة",
    page_icon="🤖",
    layout="centered",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
    .main .block-container { direction: rtl; text-align: right; }
    .stChatMessage { direction: rtl; text-align: right; }
    [data-testid="stSidebar"] { direction: rtl; text-align: right; }
    [data-testid="stMetric"] { direction: rtl; text-align: right; }
    </style>
    """,
    unsafe_allow_html=True,
)

if "console" not in st.session_state:
    st.session_state.console = CommanderConsole()

if "messages" not in st.session_state:
    st.session_state.messages = [
        {
            "role": "assistant",
            "content": (
                "أهلاً بك أيها القائد. أنا جاهز لقراءة أوامرك وأسئلتك.\n\n"
                "- **للرد الذكي الحر (أقوى فهم لغوي):** افتح القائمة الجانبية (`>>`) وأدخل مفتاح **Gemini** أو **Groq** أو **OpenRouter** المجاني.\n"
                "- **في الوضع المجاني بدون مفتاح (`MOCK`):** أجيبك من بيانات الجلسة والوكلاء والتقارير (جرّب السؤال: *ماذا فعل فريق الوكلاء* أو *تقرير* أو *العوائق*)."
            ),
        }
    ]

console: CommanderConsole = st.session_state.console


def build_smart_mock_reply(prompt: str, internal_out: dict[str, Any], history: list[dict[str, str]]) -> str:
    lowered = prompt.strip().lower()
    report = console.load_evolution_report()

    try:
        agents = console.trainer._registered_agent_ids()
    except Exception:
        agents = ["agent_project_manager_agent"]

    user_turns = [m["content"] for m in history if m.get("role") == "user"]
    recent_cmds = user_turns[-4:] if user_turns else [prompt]

    action = internal_out.get("action")

    if action == "full_training_campaign":
        s = internal_out.get("summary", {})
        note_line = (
            f"\n- **ملاحظة مرونة:** تم تجاوز `{s.get('bypassed_error', '')}` بأمان."
            if s.get("fallback_used")
            else ""
        )
        return (
            f"✅ **اكتملت دورة التدريب (`MOCK`):**\n"
            f"- **التمارين المنفّذة:** {s.get('total_drills', 0)}\n"
            f"- **مقترحات الترقية:** {s.get('gated_proposals_count', 0)}\n"
            f"- **الوكلاء المتتبَّعون:** {s.get('readiness', {}).get('tracked_agents', len(agents))}{note_line}"
        )

    if action == "evolution_report":
        if not report:
            return (
                "📊 **حالة التقرير التراكمي (`state/night_evolution_report.json`):**\n"
                "- لا يوجد ملف تقرير محفوظ حالياً أو لم يُسجّل بعد.\n"
                "- راجع تبويب **📊 التقارير والتطوير** لمتابعة البيانات عند توفرها."
            )
        return (
            f"📊 **ملخص التقرير التراكمي:**\n"
            f"- **الورديات المنجزة:** {report.get('total_shifts_completed', 0)}\n"
            f"- **التمارين التراكمية:** {report.get('cumulative_drills', 0)}\n"
            f"- **المراحل المنجزة:** {report.get('cumulative_phases_completed', 0)}\n"
            f"- **العوائق المتجاوزة:** {report.get('cumulative_obstacles_bypassed', 0)}\n"
            f"- **آخر تحديث (UTC):** `{report.get('last_updated_utc', 'غير متوفر')}`"
        )

    if action == "obstacle_audit":
        obs_list = internal_out.get("obstacles", [])
        return (
            f"🛡️ **ملخص العوائق والتعافي الذاتي:**\n"
            f"- **إجمالي العوائق المتجاوزة:** {internal_out.get('total_bypassed', 0)}\n"
            f"- **العوائق المسجلة حديثاً:** {len(obs_list)}\n"
            f"- يمكنك فحص التفاصيل في تبويب **🛡️ العوائق**."
        )

    if action == "open_provider_check":
        st_info = internal_out.get("provider_status", {})
        return (
            f"🔌 **فحص المزود (`{st_info.get('provider')}`):**\n"
            f"- **العنوان:** `{st_info.get('base_url')}`\n"
            f"- **النموذج:** `{st_info.get('default_model')}`\n"
            f"- **المفتاح متوفر في البيئة:** `{st_info.get('env_key_present')}`"
        )

    # فهم أسئلة متابعة الفريق والأداء
    if any(k in lowered for k in ("فريق", "الوكلاء", "ماذا فعل", "سويت", "انجزت", "إنجازاتك", "حالك")):
        cmds_preview = " | ".join(recent_cmds[-3:])
        return (
            f"👥 **ماذا فعل الفريق والنظام في هذه الجلسة (`MOCK`):**\n"
            f"- **الوكيل المكلّف حالياً:** `{internal_out.get('assigned_agent', 'agent_project_manager_agent')}` (ضمن فريق يضم {len(agents)} وكلاء مسجلين).\n"
            f"- **المهمة المسجّلة:** `{internal_out.get('task_id', 'cmd')}`.\n"
            f"- **آخر توجيهاتك التي استقبلتها الجلسة:** {cmds_preview}.\n"
            f"- **حالة السجل الليلي:** ورديات={report.get('total_shifts_completed', 0)}، عوائق متجاوزة={report.get('cumulative_obstacles_bypassed', 0)}.\n"
            f"- *ملاحظة:* في وضع `MOCK` لا يولّد النظام نصوصاً حوارية حرة؛ لتفعيل حوار يشرح التفاصيل بدقة، أضف مفتاح **Gemini** أو **Groq** المجاني من القائمة الجانبية (`>>`)."
        )

    # فهم طلبات تطوير الفهم اللغوي والصياغة
    if any(k in lowered for k in ("لغو", "لغتي", "افهم", "تفهم", "صياغ", "لغة")):
        return (
            "🧠 **توضيح حول الفهم اللغوي والقدرات الحالية:**\n"
            "- **ما أستطيع فعله الآن (`MOCK`):** تصنيف الأوامر الشائعة (مثل *تدريب*، *تقرير*، *عوائق*، *فريق*، *مزود*) وتسجيل المهام بأمان دون توقف.\n"
            "- **لماذا لا أستطيع توليد حوار لغوي حر ومرن الآن؟** لأنني أعمل بدون مفتاح نموذج لغوي (`LLM`) نشط في الجلسة الحالية.\n"
            "- **الخطوة العملية:** متى ربطت مفتاح **Gemini** (`gemini-2.5-flash`) أو **Groq** (`llama-3.3-70b-versatile`) المجاني، سأقرأ سؤالك بحرية وأجيبك مباشرة بلغتك."
        )

    return (
        f"**تم تسجيل توجيهك:** «{prompt}»\n"
        f"- **الوكيل المكلّف:** `{internal_out.get('assigned_agent', 'agent_project_manager_agent')}`\n"
        f"- **معرّف المهمة:** `{internal_out.get('task_id', 'cmd')}`\n"
        f"- **الوضع الحالي:** `MOCK` (تكلفة `$0.0` — لتفعيل الردود الحوارية الحرة أضف مفتاحاً مجانياً من القائمة الجانبية `>>`)."
    )


def call_free_provider_llm(
    user_message: str,
    internal_out: dict[str, Any],
    history: list[dict[str, str]],
    provider: str,
    api_key: str,
    base_url: str,
    model_name: str,
) -> str:
    report = console.load_evolution_report()
    system_prompt = (
        "أنت الوكيل القائد لمنظومة GeoLink AI. "
        f"إحصاءات التطور الحالية: ورديات={report.get('total_shifts_completed', 0)}، "
        f"تمارين={report.get('cumulative_drills', 0)}، عوائق متجاوزة={report.get('cumulative_obstacles_bypassed', 0)}. "
        f"نتيجة التنفيذ الداخلي: {json.dumps(internal_out, ensure_ascii=False)}. "
        "أجب بالعربية بوضوح ومباشرة على سؤال أو أمر القائد، واشرح ما تم أو ما هو متاح بصدق ودقة."
    )

    clean_key = api_key.strip()

    if provider == "Google Gemini (مجاني)":
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name.strip()}:generateContent?key={clean_key}"
        )
        contents = []
        for m in history[-6:]:
            role = "user" if m["role"] == "user" else "model"
            contents.append({"role": role, "parts": [{"text": m["content"]}]})
        contents.append({"role": "user", "parts": [{"text": user_message}]})

        payload = json.dumps(
            {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": contents,
                "generationConfig": {"temperature": 0.4},
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["candidates"][0]["content"]["parts"][0]["text"]

    endpoint = base_url.rstrip("/") + "/chat/completions"
    chat_messages = [{"role": "system", "content": system_prompt}]
    for m in history[-6:]:
        chat_messages.append({"role": m["role"], "content": m["content"]})
    chat_messages.append({"role": "user", "content": user_message})

    payload = json.dumps(
        {
            "model": model_name.strip(),
            "messages": chat_messages,
            "temperature": 0.4,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {clean_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]


with st.sidebar:
    st.subheader("⚙️ إعدادات المزود المجاني")
    st.caption(f"الحد المالي: `${console.config.budget_cap_usd}` | الوضع: `MOCK`")

    provider_choice = st.selectbox(
        "المزود",
        [
            "Groq (مجاني 100%)",
            "Google Gemini (مجاني)",
            "OpenRouter (نماذج مجانية)",
            "DeepSeek",
        ],
    )

    presets = {
        "Groq (مجاني 100%)": (
            "https://api.groq.com/openai/v1",
            "llama-3.3-70b-versatile",
            os.getenv("GROQ_API_KEY", ""),
        ),
        "Google Gemini (مجاني)": (
            "https://generativelanguage.googleapis.com/v1beta",
            "gemini-2.5-flash",
            os.getenv("GEMINI_API_KEY", ""),
        ),
        "OpenRouter (نماذج مجانية)": (
            "https://openrouter.ai/api/v1",
            "deepseek/deepseek-r1:free",
            os.getenv("OPENROUTER_API_KEY", ""),
        ),
        "DeepSeek": (
            "https://api.deepseek.com",
            "deepseek-chat",
            os.getenv("DEEPSEEK_API_KEY", ""),
        ),
    }

    default_url, default_model, env_key = presets[provider_choice]
    api_key_input = st.text_input(
        "مفتاح API المجاني",
        value=env_key,
        type="password",
        placeholder="اختياري...",
    )
    base_url_input = st.text_input("Base URL", value=default_url)
    model_input = st.text_input("النموذج", value=default_model)

    st.divider()
    if st.button("🚀 تشغيل التدريب الشامل", use_container_width=True):
        res = console.execute_command("تدريب شامل")
        s = res["summary"]
        note_line = (
            f"\n- ملاحظة مرونة: تم تجاوز `{s.get('bypassed_error', '')}` بأمان."
            if s.get("fallback_used")
            else ""
        )
        st.session_state.messages.append(
            {
                "role": "assistant",
                "content": (
                    f"✅ **اكتمل التدريب الشامل:**\n"
                    f"- التمارين: **{s['total_drills']}**\n"
                    f"- مقترحات الترقية: **{s['gated_proposals_count']}**{note_line}"
                ),
            }
        )
        st.rerun()

    if st.button("🧹 مسح المحادثة", use_container_width=True):
        st.session_state.messages = st.session_state.messages[:1]
        st.rerun()

st.title("🤖 GeoLink AI — غرفة القيادة")

tab_chat, tab_reports, tab_obstacles = st.tabs(
    ["💬 المحادثة والأوامر", "📊 التقارير والتطوير", "🛡️ العوائق"]
)

with tab_chat:
    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    if prompt := st.chat_input("اكتب رسالتك أو أمرك هنا..."):
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        with st.chat_message("assistant"):
            with st.spinner("جاري الفهم والتنفيذ..."):
                try:
                    internal_out = console.execute_command(prompt)
                except Exception as exc:
                    internal_out = {
                        "command": prompt,
                        "action": "resilient_fallback",
                        "mode": "mock",
                        "fallback_error": str(exc)[:180],
                    }

                if api_key_input.strip():
                    try:
                        reply = call_free_provider_llm(
                            user_message=prompt,
                            internal_out=internal_out,
                            history=st.session_state.messages[:-1],
                            provider=provider_choice,
                            api_key=api_key_input,
                            base_url=base_url_input,
                            model_name=model_input,
                        )
                    except urllib.error.HTTPError as http_err:
                        err_msg = http_err.read().decode("utf-8", errors="ignore")
                        reply = (
                            f"⚠️ خطأ من المزود (`{http_err.code}`): `{err_msg[:180]}`\n\n"
                            + build_smart_mock_reply(prompt, internal_out, st.session_state.messages[:-1])
                        )
                    except Exception as exc:
                        reply = (
                            f"⚠️ تعذّر الاتصال بالمزود (`{exc}`).\n\n"
                            + build_smart_mock_reply(prompt, internal_out, st.session_state.messages[:-1])
                        )
                else:
                    reply = build_smart_mock_reply(prompt, internal_out, st.session_state.messages[:-1])

                st.markdown(reply)
                st.session_state.messages.append({"role": "assistant", "content": reply})

with tab_reports:
    st.subheader("📊 التقارير وخطة التطوير")
    report = console.load_evolution_report()
    if not report:
        st.info("لا يوجد تقرير محفوظ في `state/night_evolution_report.json` حتى الآن.")
    else:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("الورديات", report.get("total_shifts_completed", 0))
        c2.metric("التمارين", report.get("cumulative_drills", 0))
        c3.metric("المراحل", report.get("cumulative_phases_completed", 0))
        c4.metric("العوائق المتجاوزة", report.get("cumulative_obstacles_bypassed", 0))

        roadmap = report.get("roadmap_progress", {})
        if roadmap:
            st.markdown("### 🗺️ مراحل خطة التطوير")
            st.dataframe(
                [
                    {
                        "المرحلة": k,
                        "الوصف": v.get("last_note", "-"),
                        "الدورات": v.get("runs", 0),
                        "الحالة": v.get("status", "-"),
                    }
                    for k, v in roadmap.items()
                ],
                use_container_width=True,
                hide_index=True,
            )

        if report.get("shifts_history"):
            with st.expander("🕒 سجل الورديات"):
                st.json(report["shifts_history"][-5:])

with tab_obstacles:
    st.subheader("🛡️ العوائق والتعافي الذاتي")
    report = console.load_evolution_report()
    obstacles = report.get("recent_obstacles", [])
    if not obstacles:
        st.success("لا توجد عوائق مسجلة حالياً.")
    else:
        for i, obs in enumerate(reversed(obstacles), start=1):
            with st.expander(f"عائق #{i} — {obs.get('phase_id', 'N/A')} ({obs.get('error_type', 'Error')})"):
                st.markdown(f"- **الوقت:** `{obs.get('timestamp_utc', 'N/A')}`")
                st.markdown(f"- **السبب:** `{obs.get('message', '')}`")
                st.markdown(f"- **المعالجة:** {obs.get('bypass_action', '')}")
