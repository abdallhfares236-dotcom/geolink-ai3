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
                "أهلاً بك أيها القائد. أنا جاهز لقراءة أوامرك وتنفيذها مع الفريق.\n\n"
                "- **للرد الذكي المجاني:** افتح القائمة الجانبية (`>>`) وأدخل مفتاح **Groq** أو **Gemini** أو **OpenRouter** المجاني.\n"
                "- **بدون مفتاح:** اكتب أمرك مباشرة (مثل: *تدريب شامل*، *تقرير*، *العوائق*، أو *اقترح مهام طويلة الأمد*)."
            ),
        }
    ]

console: CommanderConsole = st.session_state.console

LONG_TERM_PROPOSED_TASKS = [
    "1. **تدقيق الاستقرار الذاتي وتجاوز الأعطال:** مراجعة جميع وحدات المشروع وحصر أي نقاط فشل محتملة وبناء اختبارات تلقائية تمنع توقف النظام.",
    "2. **تطوير قدرات التخطيط وفهم الأوامر:** تحسين تصنيف التوجيهات المعقدة وتقسيمها إلى خطوات تنفيذية قابلة للقياس مع بوابة موافقة واضحة.",
    "3. **إتقان التعامل مع الأدوات والمزودات المجانية:** توحيد الربط مع المزودات المجانية والنماذج المفتوحة مع التراجع التلقائي الآمن لوضع `MOCK` عند الحاجة.",
    "4. **التوثيق والتدريب التراكمي للورديات:** توثيق الدروس والمقترحات في سجل مستمر يقرأه القائد في أي وقت لتقييم التقدم خطوة بخطوة.",
]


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
        "أجب بالعربية بوضوح، واشرح كيف فهمت أمر القائد وما الخطوات المنفذة أو المقترحة."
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
                        reply = f"⚠️ خطأ من المزود (`{http_err.code}`): `{err_msg[:180]}`"
                    except Exception as exc:
                        reply = f"⚠️ تعذّر الاتصال بالمزود (`{exc}`)؛ تم تنفيذ الأمر محلياً في وضع `MOCK`."
                else:
                    action = internal_out.get("action")
                    if action == "full_training_campaign":
                        s = internal_out["summary"]
                        reply = (
                            f"✅ **تم تنفيذ حملة التدريب الشاملة:**\n"
                            f"- عدد التمارين: **{s['total_drills']}**\n"
                            f"- المقترحات بانتظار موافقتك: **{s['gated_proposals_count']}**"
                        )
                    elif action == "evolution_report":
                        rep = internal_out.get("report", {})
                        reply = (
                            f"📊 **تقرير التطور التراكمي:**\n"
                            f"- الورديات المنجزة: **{rep.get('total_shifts_completed', 0)}**\n"
                            f"- التمارين التراكمية: **{rep.get('cumulative_drills', 0)}**\n"
                            f"- مراحل الخطة المنجزة: **{rep.get('cumulative_phases_completed', 0)}**\n"
                            f"- العوائق المتجاوزة: **{rep.get('cumulative_obstacles_bypassed', 0)}**"
                        )
                    elif action == "obstacle_audit":
                        obs_list = internal_out.get("obstacles", [])
                        reply = (
                            f"🛡️ **تقرير العوائق:**\n"
                            f"- إجمالي العوائق المتجاوزة: **{internal_out.get('total_bypassed', 0)}**\n"
                            f"- العوائق المسجلة حديثاً: **{len(obs_list)}** (راجع تبويب *العوائق* للتفاصيل)."
                        )
                    elif action == "open_provider_check":
                        st_info = internal_out.get("provider_status", {})
                        reply = (
                            f"🔌 **فحص المزود (`{st_info.get('provider')}`):**\n"
                            f"- العنوان: `{st_info.get('base_url')}`\n"
                            f"- النموذج: `{st_info.get('default_model')}`\n"
                            f"- المفتاح متوفر في البيئة: `{st_info.get('env_key_present')}`"
                        )
                    else:
                        wants_long_term = any(
                            k in prompt.lower() for k in ("مهام", "طويل", "اقترح", "خطة", "تطوير")
                        )
                        extra_tasks = (
                            "\n\n**المهام التطويرية طويلة الأمد المقترحة للتنفيذ:**\n"
                            + "\n".join(LONG_TERM_PROPOSED_TASKS)
                            if wants_long_term
                            else ""
                        )
                        reply = (
                            f"**تم استلام وتنفيذ أمرك:** «{prompt}»\n"
                            f"- **معرّف المهمة:** `{internal_out.get('task_id', 'cmd_resilient')}`\n"
                            f"- **الوكيل المكلّف:** `{internal_out.get('assigned_agent', 'lead')}`\n"
                            f"- **الوضع:** `MOCK` (تكلفة `$0.0`)"
                            f"{extra_tasks}"
                        )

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
