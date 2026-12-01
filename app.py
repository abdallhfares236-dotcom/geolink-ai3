from __future__ import annotations

import streamlit as st

from geolink_command_interface import CommanderConsole

st.set_page_config(
    page_title="GeoLink AI | القائد والفريق",
    page_icon="🤖",
    layout="centered",
)

st.markdown(
    """
    <style>
    .stApp { direction: rtl; text-align: right; }
    .stChatMessage { direction: rtl; text-align: right; }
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
                "أهلاً بك أيها القائد. أنا المنسّق العام لمنظومة **GeoLink AI**، وفريقي المكون من 16 وكيلاً جاهز لتنفيذ أوامرك "
                "في الوضع المجاني الآمن (`MOCK`). اكتب توجيهك في الأسفل أو اختر أحد الإجراءات السريعة من القائمة الجانبية."
            ),
        }
    ]

console: CommanderConsole = st.session_state.console

with st.sidebar:
    st.header("لوحة قيادة GeoLink")
    st.caption(f"الوضع النشط: `{console.config.mode.value.upper()}` | التكلفة: `$0.0`")
    st.divider()

    if st.button("🚀 تشغيل التدريب الشامل للفريق", use_container_width=True):
        res = console.execute_command("تدريب شامل للقائد والفريق")
        summary = res["summary"]
        reply = (
            f"✅ اكتملت حملة التدريب الشاملة بنجاح:\n"
            f"- **التمارين المنفّذة:** {summary['total_drills']}\n"
            f"- **مقترحات التطوير المعلّقة لموافقتك:** {summary['gated_proposals_count']}\n"
            f"- **الوكلاء المتتبَّعون:** {summary['readiness']['tracked_agents']}"
        )
        st.session_state.messages.append({"role": "assistant", "content": reply})

    if st.button("🔌 فحص الربط مع DeepSeek", use_container_width=True):
        res = console.execute_command("فحص الربط مع deepseek")
        status = res["provider_status"]
        reply = (
            f"📡 حالة موصل **DeepSeek**:\n"
            f"- **الرابط:** `{status['base_url']}`\n"
            f"- **النموذج الافتراضي:** `{status['default_model']}`\n"
            f"- **وضع التشغيل الآمن الحالي:** `{status['safe_fallback_mode']}`\n"
            f"- **جاهزية الاتصال الحي:** `{'نعم' if status['live_ready'] else 'بانتظار المفتاح وتفعيل LIVE'}`"
        )
        st.session_state.messages.append({"role": "assistant", "content": reply})

    if st.button("🧹 مسح سجل المحادثة", use_container_width=True):
        st.session_state.messages = st.session_state.messages[:1]
        st.rerun()

st.title("🤖 GeoLink AI — غرفة القيادة")

for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

if prompt := st.chat_input("اكتب أمرك أو توجيهك للوكيل القائد هنا..."):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    output = console.execute_command(prompt)
    action = output.get("action")

    if action == "full_training_campaign":
        summary = output["summary"]
        reply = (
            f"✅ **تم تنفيذ التدريب الشامل في وضع `{output['mode']}`:**\n"
            f"- عدد التمارين: **{summary['total_drills']}**\n"
            f"- مقترحات الترقية بانتظار موافقتك: **{summary['gated_proposals_count']}**"
        )
    elif action == "open_provider_check":
        st_info = output["provider_status"]
        reply = (
            f"🔌 **فحص المزود المفتوح (`{st_info['provider']}`):**\n"
            f"- العنوان: `{st_info['base_url']}`\n"
            f"- النموذج: `{st_info['default_model']}`\n"
            f"- الوضع الحالي: `{st_info['current_mode']}` (آمن ومجاني)"
        )
    else:
        res = output.get("result", {})
        raw_resp = res.get("response") or res.get("content") or str(res)
        reply = (
            f"**تم استلام التوجيه وتنفيذه (`{output.get('task_id')}`):**\n\n"
            f"{raw_resp}\n\n"
            f"*(المزوّد: `{res.get('provider', 'mock')}` | الوضع: `{output.get('mode')}`)*"
        )

    st.session_state.messages.append({"role": "assistant", "content": reply})
    with st.chat_message("assistant"):
        st.markdown(reply)
