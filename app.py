from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

import streamlit as st

from geolink_command_interface import CommanderConsole

st.set_page_config(
    page_title="GeoLink AI | القائد والفريق",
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
                "أهلاً بك أيها القائد. أنا المنسّق العام لمنظومة **GeoLink AI**، وفريقي المكون من 16 وكيلاً جاهز لتنفيذ أوامرك.\n\n"
                "- **للرد الذكي الحيّ:** افتح القائمة الجانبية (`>>`) وأدخل مفتاح **DeepSeek** أو أي مزود مفتوح.\n"
                "- **للعمل المجاني بدون مفتاح:** اكتب رسالتك أو أمرك مباشرة في الأسفل وسأرد عليك وأوزّع المهام على الفريق."
            ),
        }
    ]

console: CommanderConsole = st.session_state.console


def call_live_commander_llm(
    user_message: str,
    history: list[dict[str, str]],
    api_key: str,
    base_url: str,
    model_name: str,
) -> str:
    agents_list = ", ".join(console.trainer._registered_agent_ids())
    system_prompt = (
        "أنت الوكيل القائد والمنسق العام لمنظومة GeoLink AI، تدير فريقاً من 16 وكيلاً متخصصاً "
        f"({agents_list}). "
        "تحدث بالعربية بوضوح واحترافية، واستقبل توجيهات القائد البشري، وحوّلها إلى خطوات عملية أو أكواد أو قرارات، "
        "واحترم مبادئ الحوكمة والحد الأدنى للصلاحيات وعدم تنفيذ تغييرات خطيرة دون موافقة القائد."
    )

    chat_messages = [{"role": "system", "content": system_prompt}]
    for m in history[-8:]:
        chat_messages.append({"role": m["role"], "content": m["content"]})
    chat_messages.append({"role": "user", "content": user_message})

    endpoint = base_url.rstrip("/") + "/chat/completions"
    payload = json.dumps(
        {
            "model": model_name,
            "messages": chat_messages,
            "temperature": 0.4,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key.strip()}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]


with st.sidebar:
    st.subheader("لوحة قيادة GeoLink")
    st.caption(f"الوضع الداخلي: `{console.config.mode.value.upper()}`")

    st.markdown("**🔌 ربط عقل المحادثة (DeepSeek / مفتوح)**")
    provider_preset = st.selectbox(
        "المزود",
        ["DeepSeek", "Groq (مجاني)", "OpenRouter", "مخصص (Custom URL)"],
    )

    default_urls = {
        "DeepSeek": ("https://api.deepseek.com/v1", "deepseek-chat"),
        "Groq (مجاني)": ("https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
        "OpenRouter": ("https://openrouter.ai/api/v1", "deepseek/deepseek-chat"),
        "مخصص (Custom URL)": ("https://api.deepseek.com/v1", "deepseek-chat"),
    }
    preset_url, preset_model = default_urls[provider_preset]

    api_key_input = st.text_input(
        "مفتاح API (اختياري)",
        value=os.getenv("DEEPSEEK_API_KEY", ""),
        type="password",
        placeholder="sk-...",
    )
    base_url_input = st.text_input("رابط API Base URL", value=preset_url)
    model_input = st.text_input("اسم النموذج", value=preset_model)

    st.divider()

    if st.button("🚀 تشغيل التدريب الشامل للفريق", use_container_width=True):
        try:
            res = console.execute_command("تدريب شامل للقائد والفريق")
            summary = res["summary"]
            reply = (
                f"✅ **اكتملت حملة التدريب الشاملة بنجاح:**\n"
                f"- **التمارين المنفّذة:** {summary['total_drills']}\n"
                f"- **مقترحات التطوير بانتظار موافقتك:** {summary['gated_proposals_count']}\n"
                f"- **الوكلاء المتتبَّعون:** {summary['readiness']['tracked_agents']}"
            )
        except Exception as exc:
            reply = f"⚠️ تعذّر إكمال التدريب: `{exc}`"
        st.session_state.messages.append({"role": "assistant", "content": reply})
        st.rerun()

    if st.button("👥 عرض قائمة الوكلاء المسجلين", use_container_width=True):
        agents = console.trainer._registered_agent_ids()
        reply = "**فريق الوكلاء المسجّل تحت قيادتي:**\n" + "\n".join(f"- `{a}`" for a in agents)
        st.session_state.messages.append({"role": "assistant", "content": reply})
        st.rerun()

    if st.button("🧹 مسح سجل المحادثة", use_container_width=True):
        st.session_state.messages = st.session_state.messages[:1]
        st.rerun()

st.title("🤖 GeoLink AI — غرفة القيادة")

for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

if prompt := st.chat_input("اكتب رسالتك أو توجيهك للوكيل القائد هنا..."):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        with st.spinner("الوكيل القائد يعالج توجيهك..."):
            # تسجيل التوجيه في سجل المنظومة الداخلي دائماً
            internal_out = console.execute_command(prompt)

            if api_key_input.strip():
                try:
                    reply = call_live_commander_llm(
                        user_message=prompt,
                        history=st.session_state.messages[:-1],
                        api_key=api_key_input,
                        base_url=base_url_input,
                        model_name=model_input,
                    )
                except urllib.error.HTTPError as http_err:
                    err_body = http_err.read().decode("utf-8", errors="ignore")
                    reply = f"⚠️ خطأ من المزود (`{http_err.code}`): `{err_body[:200]}`"
                except Exception as exc:
                    reply = f"⚠️ تعذّر الاتصال بالمزود الحي (`{exc}`)، تم تسجيل المهمة محلياً."
            else:
                action = internal_out.get("action")
                if action == "full_training_campaign":
                    summary = internal_out["summary"]
                    reply = (
                        f"✅ **تم تنفيذ التدريب الشامل في وضع `{internal_out['mode']}`:**\n"
                        f"- عدد التمارين: **{summary['total_drills']}**\n"
                        f"- مقترحات الترقية بانتظار موافقتك: **{summary['gated_proposals_count']}**"
                    )
                elif action == "open_provider_check":
                    st_info = internal_out["provider_status"]
                    reply = (
                        f"🔌 **فحص المزود المفتوح (`{st_info['provider']}`):**\n"
                        f"- العنوان: `{st_info['base_url']}`\n"
                        f"- النموذج: `{st_info['default_model']}`\n"
                        f"- أدخل مفتاح API في القائمة الجانبية (`>>`) لتفعيل المحادثة الحيّة."
                    )
                else:
                    agents_count = len(console.trainer._registered_agent_ids())
                    reply = (
                        f"**استلمت توجيهك أيها القائد:** «{prompt}»\n\n"
                        f"- **حالة التنفيذ الداخلي:** تم تسجيل المهمة (`{internal_out.get('task_id')}`) وتنسيقها مع الفريق ({agents_count} وكيلاً) في وضع `MOCK` المجاني.\n"
                        f"- **ملاحظة:** لكي أردّ عليك بنقاش مفتوح وذكي على كل رسالة، افتح القائمة الجانبية (`>>`) وأدخل مفتاح **DeepSeek** أو **Groq (مجاني)**."
                    )

            st.markdown(reply)
            st.session_state.messages.append({"role": "assistant", "content": reply})
