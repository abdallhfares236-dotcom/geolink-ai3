from __future__ import annotations

import ast
import json
import os
import re
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

import streamlit as st

from geolink_command_interface import CommanderConsole
from geolink_learning_engine import GeoLinkLearningEngine
from github_self_evolver import GitHubSelfEvolver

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


def _clean_single_line(val: str | None) -> str:
    """تنظيف أي نص من أحرف التحكم والأسطر الجديدة والمسافات الزائدة."""
    if not val:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(val))
    return re.sub(r"\s+", " ", cleaned).strip().strip("'\"")


def _clean_base_url(val: str | None, fallback: str) -> str:
    """تنظيف رابط المزود وضمان خلوه من تنسيق ماركداون أو أسطر جديدة."""
    raw = _clean_single_line(val)
    md_match = re.search(r"\]\((https?://[^)\s]+)\)", raw)
    if md_match:
        raw = md_match.group(1)
    url_match = re.search(r"(https?://[^\s)\]>]+)", raw)
    candidate = (url_match.group(1) if url_match else raw).rstrip("/")
    if candidate.startswith(("http://", "https://")):
        return candidate
    return fallback.rstrip("/")


if "console" not in st.session_state:
    st.session_state.console = CommanderConsole()

if "messages" not in st.session_state:
    st.session_state.messages = [
        {
            "role": "assistant",
            "content": (
                "أهلاً بك أيها القائد. أنا جاهز لقراءة أوامرك، والبحث في الويب، ومحاورتك، "
                "وبناء قدراتي البرمجية وتعلّم الدروس ورفعها إلى GitHub بأمان.\n\n"
                "- **للبحث في الويب:** ابدأ رسالتك بكلمة *ابحث* أو *ابحث في الويب*.\n"
                "- **لبناء مهارة وتعلّمها:** اطلب مثل *ابحث في الويب عن ... ثم طوّر مهارة جديدة في الوكيل وادفعها إلى GitHub*.\n"
                "- **لتعديل ملف محدد:** اذكر اسم الملف مثل *طوّر ملف geolink_evolved_skills.py ...*."
            ),
        }
    ]

console: CommanderConsole = st.session_state.console
evolver = GitHubSelfEvolver()
learning_engine = GeoLinkLearningEngine(evolver)


def should_search_web(prompt: str) -> bool:
    """تحديد ما إذا كان الطلب يستدعي البحث في الويب."""
    text = prompt.strip().lower()
    if not text:
        return False
    web_keywords = (
        "ابحث",
        "بحث",
        "في الويب",
        "بالويب",
        "انترنت",
        "الإنترنت",
        "أخبار",
        "اخبار",
        "ما الجديد",
        "أحدث",
        "احدث",
        "سعر",
        "تحديث",
        "search",
        "google",
        "web",
    )
    return any(k in text for k in web_keywords)


def clean_search_query(prompt: str) -> str:
    """تنظيف عبارة البحث من الكلمات التمهيدية لزيادة دقة النتائج."""
    q = _clean_single_line(prompt)
    prefixes = [
        "ابحث في الويب عن",
        "ابحث في الويب",
        "ابحث عن",
        "ابحث",
        "بحث عن",
        "ما الجديد حول",
        "ما الجديد عن",
    ]
    lower_q = q.lower()
    for p in prefixes:
        if lower_q.startswith(p):
            q = q[len(p) :].strip(" :،-؟?")
            break
    split_markers = [" ثم طوّر", " ثم طور", " ثم ابنِ", " ثم ابن", " وادفعها", " وارفعها"]
    for marker in split_markers:
        if marker in q:
            q = q.split(marker, 1)[0].strip()
            break
    return q or _clean_single_line(prompt)


def search_web_free(query: str, max_results: int = 4) -> list[dict[str, str]]:
    """بحث ويب مجاني بدون مفتاح مدفوع."""
    cleaned = clean_search_query(query)
    if not cleaned:
        return []

    results: list[dict[str, str]] = []

    try:
        from duckduckgo_search import DDGS  # type: ignore

        with DDGS() as ddgs:
            for item in ddgs.text(cleaned, max_results=max_results):
                results.append(
                    {
                        "title": _clean_single_line(item.get("title", "")),
                        "url": _clean_single_line(item.get("href", "")),
                        "snippet": _clean_single_line(item.get("body", "")),
                    }
                )
        if results:
            return results[:max_results]
    except Exception:
        pass

    try:
        encoded_q = urllib.parse.quote_plus(cleaned)
        url = (
            f"https://api.duckduckgo.com/?q={encoded_q}"
            f"&format=json&no_html=1&skip_disambig=1"
        )
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "GeoLink-AI-Agent/2.0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        if data.get("AbstractText"):
            results.append(
                {
                    "title": _clean_single_line(data.get("Heading") or cleaned),
                    "url": _clean_single_line(data.get("AbstractURL") or "https://duckduckgo.com"),
                    "snippet": _clean_single_line(data.get("AbstractText")),
                }
            )

        for topic in data.get("RelatedTopics", [])[:max_results]:
            if isinstance(topic, dict) and topic.get("Text"):
                txt = _clean_single_line(topic.get("Text"))
                results.append(
                    {
                        "title": txt[:80],
                        "url": _clean_single_line(topic.get("FirstURL") or "https://duckduckgo.com"),
                        "snippet": txt,
                    }
                )
    except Exception:
        pass

    return results[:max_results]


def format_web_results_markdown(web_results: list[dict[str, str]]) -> str:
    """تنسيق نتائج البحث للعرض المباشر."""
    if not web_results:
        return "🌐 **البحث في الويب:** لم يتم العثور على نتائج واضحة حالياً أو تعذّر الوصول للشبكة."

    lines = ["🌐 **نتائج البحث في الويب:**"]
    for idx, item in enumerate(web_results, start=1):
        title = item.get("title") or f"نتيجة {idx}"
        snippet = item.get("snippet") or "لا يوجد مقتطف متاح."
        url = item.get("url") or ""
        if url:
            lines.append(f"{idx}. **{title}** — {snippet} ([المصدر]({url}))")
        else:
            lines.append(f"{idx}. **{title}** — {snippet}")
    return "\n".join(lines)


def should_evolve_file(prompt: str) -> str | None:
    """استخراج مسار الملف إذا طلب المستخدم تطوير/تعديل/إنشاء/رفع/بناء قدرة."""
    text = prompt.strip()
    lower = text.lower()

    # تجنب اعتبار طلبات الاقتراح أو الاستفسار المجرد أوامر تعديل ملفات
    pure_advice_starts = ("اقترح", "ما رأيك", "اشرح", "لماذا", "كيف")
    if any(lower.startswith(p) for p in pure_advice_starts) and not re.search(
        r"\.(?:py|json|md|txt)\b", text
    ):
        return None

    evolve_markers = (
        "طوّر",
        "طور",
        "تطوير",
        "عدل",
        "عدّل",
        "تعديل",
        "حدث",
        "حدّث",
        "تحديث",
        "أنشئ",
        "انشئ",
        "أضف",
        "اضف",
        "ابنِ",
        "ابن",
        "بناء",
        "ارفع",
        "رفع",
        "ادفع",
        "دفع",
        "جيت هوب",
        "جيتهب",
        "github",
        "evolve",
        "update",
        "push",
        "build",
    )
    if not any(m in lower for m in evolve_markers):
        return None

    match = re.search(r"([A-Za-z0-9_./-]+\.(?:py|json|md|txt))", text)
    if match:
        return _clean_single_line(match.group(1))

    return "geolink_evolved_skills.py"


def call_free_provider_llm(
    user_message: str,
    internal_out: dict[str, Any],
    history: list[dict[str, str]],
    provider: str,
    api_key: str,
    base_url: str,
    model_name: str,
    web_results: list[dict[str, str]] | None = None,
    system_override: str | None = None,
) -> str:
    """استدعاء النموذج المجاني مع تزويده بنتائج البحث وحالة المنظومة."""
    report = console.load_evolution_report()
    web_context = ""
    if web_results:
        web_context = (
            "\nنتائج البحث من الويب:\n"
            + json.dumps(web_results, ensure_ascii=False)
        )

    system_prompt = system_override or (
        "أنت الوكيل القائد لمنظومة GeoLink AI. "
        f"إحصاءات التطور الحالية: ورديات={report.get('total_shifts_completed', 0)}، "
        f"تمارين={report.get('cumulative_drills', 0)}، عوائق متجاوزة={report.get('cumulative_obstacles_bypassed', 0)}. "
        f"نتيجة التنفيذ الداخلي: {json.dumps(internal_out, ensure_ascii=False)}."
        f"{web_context}\n"
        "أجب بالعربية بوضوح ومباشرة على سؤال أو أمر القائد، واستخدم نتائج البحث إن وُجدت مع الإشارة إلى المصادر."
    )

    clean_key = _clean_single_line(api_key)
    clean_model = _clean_single_line(model_name)
    clean_base = _clean_base_url(base_url, "https://generativelanguage.googleapis.com/v1beta")

    if provider == "Google Gemini (مجاني)":
        active_model = clean_model or "gemini-3.5-flash-lite"
        url = (
            f"{clean_base}/models/"
            f"{urllib.parse.quote(active_model, safe='')}:generateContent?key={urllib.parse.quote(clean_key, safe='')}"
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
                "generationConfig": {"temperature": 0.35},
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

    endpoint = clean_base + "/chat/completions"
    chat_messages = [{"role": "system", "content": system_prompt}]
    for m in history[-6:]:
        chat_messages.append({"role": m["role"], "content": m["content"]})
    chat_messages.append({"role": "user", "content": user_message})

    payload = json.dumps(
        {
            "model": clean_model,
            "messages": chat_messages,
            "temperature": 0.35,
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


def execute_self_evolution_flow(
    target_file: str,
    user_instruction: str,
    provider: str,
    api_key: str,
    base_url: str,
    model_name: str,
    web_results: list[dict[str, str]] | None = None,
) -> str:
    """بناء مهارة وتعلّمها في GitHub، أو تطوير ملف محدد بعد فحصه ورفع الدروس."""
    if not evolver.is_configured:
        return (
            "⚠️ **تعذّر التطوير التلقائي:** تأكد من ضبط `GITHUB_TOKEN` و`GITHUB_REPO` "
            "في إعدادات البيئة في Render."
        )

    clean_target = _clean_single_line(target_file) or "geolink_evolved_skills.py"
    web_section = ""
    web_context = ""
    if web_results:
        web_section = format_web_results_markdown(web_results) + "\n\n---\n\n"
        web_context = json.dumps(web_results, ensure_ascii=False)

    if clean_target == "geolink_evolved_skills.py":
        res = learning_engine.build_and_learn_skill(
            goal=user_instruction,
            provider=provider,
            api_key=api_key,
            base_url=base_url,
            model_name=model_name,
            extra_context=web_context,
        )
        if not res.get("ok"):
            return web_section + (
                f"⚠️ **تعذّر بناء المهارة الجديدة:** {res.get('error', 'خطأ غير معروف')}"
            )

        funcs = ", ".join(f"`{fn}`" for fn in res.get("functions", []))
        return web_section + (
            f"🧠 **تم بناء المهارة وتعلّمها ورفعها إلى GitHub بنجاح:**\n"
            f"- **الدوال الجديدة:** {funcs}\n"
            f"- **الاختبار الفعلي:** {res.get('test_message')}\n"
            f"- **رقم Commit:** `{res.get('commit_sha')}`\n"
            f"- **تحديث الذاكرة (`learned_lessons.json`):** {'تم بنجاح' if res.get('memory_saved') else 'تعذّر الحفظ'}\n"
            f"- **إجمالي المهارات المتعلَّمة:** **{res.get('total_learned_skills', 0)}**"
        )

    existing_content = ""
    try:
        existing_content, _ = evolver.read_file(clean_target)
    except urllib.error.HTTPError as err:
        if err.code != 404:
            return web_section + f"⚠️ تعذّرت قراءة `{clean_target}` من GitHub (رمز `{err.code}`)."
    except Exception as exc:
        return web_section + f"⚠️ خطأ أثناء قراءة `{clean_target}`: `{exc}`"

    code_system_prompt = (
        "أنت مهندس برمجيات مسؤول عن تطوير ملفات Python لمنظومة GeoLink AI. "
        "أعد المحتوى الكامل النهائي للملف المطلوب فقط بدون شرح خارجي وبدون كتل ```python أو ```. "
        "حافظ على الدوال والتعريفات القائمة واجعل الكود نظيفاً وقابلاً للتشغيل."
    )
    code_prompt = (
        f"الملف المستهدف: {clean_target}\n"
        f"المطلوب تنفيذه: {user_instruction}\n"
        f"سياق من البحث في الويب: {web_context[:1500]}\n\n"
        f"المحتوى الحالي للملف (إن وجد):\n{existing_content[:7000]}"
    )

    generated_code = call_free_provider_llm(
        user_message=code_prompt,
        internal_out={"target_file": clean_target},
        history=[],
        provider=provider,
        api_key=api_key,
        base_url=base_url,
        model_name=model_name,
        system_override=code_system_prompt,
    )
    cleaned_code = generated_code.strip()
    if cleaned_code.startswith("```"):
        cleaned_code = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned_code)
        cleaned_code = re.sub(r"\s*```$", "", cleaned_code).strip()

    if clean_target.endswith(".py"):
        try:
            ast.parse(cleaned_code)
        except SyntaxError as exc:
            mem = learning_engine.load_memory()
            learning_engine.record_lesson(
                mem,
                provider,
                "failure",
                f"فشل ast.parse عند تعديل {clean_target}: {exc.msg}",
            )
            learning_engine._save_memory_quietly(mem)
            return web_section + (
                f"⚠️ **تم إيقاف الرفع لحماية المستودع:** فشل فحص الصياغة (`ast.parse`) "
                f"في السطر `{exc.lineno}`: `{exc.msg}`."
            )

    push_res = evolver.update_or_create_file(
        file_path=clean_target,
        new_content=cleaned_code,
        commit_message=f"feat(self-evo): update {clean_target} via GeoLink commander",
    )
    if not push_res.get("ok"):
        return web_section + (
            f"⚠️ **لم يكتمل الرفع إلى GitHub:** {push_res.get('error', 'خطأ غير معروف')}"
        )

    mem = learning_engine.load_memory()
    learning_engine.record_lesson(
        mem,
        provider,
        "success",
        f"حدّث الملف {clean_target} بناءً على التوجيه: {user_instruction[:120]}",
    )
    learning_engine._save_memory_quietly(mem)

    return web_section + (
        f"🚀 **تم التطوير والرفع إلى GitHub بنجاح:**\n"
        f"- **الملف:** `{push_res.get('file')}`\n"
        f"- **رقم Commit:** `{push_res.get('commit_sha')}`\n"
        f"- **الحالة:** تم اجتياز الفحص البرمجي وتحديث الفرع `{evolver.branch}` وتوثيق الدرس."
    )


def build_smart_mock_reply(
    prompt: str,
    internal_out: dict[str, Any],
    history: list[dict[str, str]],
    web_results: list[dict[str, str]] | None = None,
) -> str:
    """توليد رد منظم في وضع MOCK بدون مفتاح API."""
    web_section = ""
    if web_results is not None:
        web_section = format_web_results_markdown(web_results) + "\n\n---\n\n"

    report = console.load_evolution_report()
    action = internal_out.get("action")

    if action == "full_training_campaign":
        s = internal_out.get("summary", {})
        return web_section + (
            f"✅ **اكتملت دورة التدريب (`MOCK`):**\n"
            f"- **التمارين المنفّذة:** {s.get('total_drills', 0)}\n"
            f"- **مقترحات الترقية:** {s.get('gated_proposals_count', 0)}"
        )

    if action == "evolution_report":
        return web_section + (
            f"📊 **ملخص التقرير التراكمي:**\n"
            f"- **الورديات المنجزة:** {report.get('total_shifts_completed', 0)}\n"
            f"- **التمارين التراكمية:** {report.get('cumulative_drills', 0)}\n"
            f"- **العوائق المتجاوزة:** {report.get('cumulative_obstacles_bypassed', 0)}"
        )

    return web_section + (
        f"**تم تسجيل توجيهك:** «{prompt}»\n"
        f"- **الوكيل المكلّف:** `{internal_out.get('assigned_agent', 'agent_project_manager_agent')}`\n"
        f"- **معرّف المهمة:** `{internal_out.get('task_id', 'cmd')}`\n"
        f"- **الوضع الحالي:** `MOCK` (تكلفة `$0.0`)."
    )


with st.sidebar:
    st.subheader("⚙️ إعدادات المزود المجاني")
    st.caption(
        f"الحد المالي: `${console.config.budget_cap_usd}` | "
        f"GitHub Evo: `{'مفعّل' if evolver.is_configured else 'غير مكتمل'}`"
    )

    provider_choice = st.selectbox(
        "المزود",
        [
            "Google Gemini (مجاني)",
            "Groq (مجاني 100%)",
            "OpenRouter (نماذج مجانية)",
            "DeepSeek",
        ],
    )

    presets = {
        "Google Gemini (مجاني)": (
            "[https://generativelanguage.googleapis.com/v1beta](https://generativelanguage.googleapis.com/v1beta)",
            "gemini-3.5-flash-lite",
            os.getenv("GEMINI_API_KEY", ""),
        ),
        "Groq (مجاني 100%)": (
            "[https://api.groq.com/openai/v1](https://api.groq.com/openai/v1)",
            "llama-3.3-70b-versatile",
            os.getenv("GROQ_API_KEY", ""),
        ),
        "OpenRouter (نماذج مجانية)": (
            "[https://openrouter.ai/api/v1](https://openrouter.ai/api/v1)",
            "deepseek/deepseek-r1:free",
            os.getenv("OPENROUTER_API_KEY", ""),
        ),
        "DeepSeek": (
            "[https://api.deepseek.com](https://api.deepseek.com)",
            "deepseek-chat",
            os.getenv("DEEPSEEK_API_KEY", ""),
        ),
    }

    default_url, default_model, env_key = presets[provider_choice]
    api_key_input = st.text_input(
        "مفتاح API المجاني",
        value=_clean_single_line(env_key),
        type="password",
        placeholder="اختياري...",
    )
    base_url_input = st.text_input("Base URL", value=default_url)
    model_input = st.text_input("النموذج", value=default_model)

    st.divider()
    if st.button("🚀 تشغيل التدريب الشامل", use_container_width=True):
        res = console.execute_command("تدريب شامل")
        s = res["summary"]
        st.session_state.messages.append(
            {
                "role": "assistant",
                "content": (
                    f"✅ **اكتمل التدريب الشامل:**\n"
                    f"- التمارين: **{s['total_drills']}**\n"
                    f"- مقترحات الترقية: **{s['gated_proposals_count']}**"
                ),
            }
        )
        st.rerun()

    if st.button("🧹 مسح المحادثة", use_container_width=True):
        st.session_state.messages = st.session_state.messages[:1]
        st.rerun()

st.title("🤖 GeoLink AI — غرفة القيادة")

tab_chat, tab_reports, tab_obstacles, tab_learning = st.tabs(
    ["💬 المحادثة والأوامر", "📊 التقارير والتطوير", "🛡️ العوائق", "🧠 المهارات والتعلّم"]
)

with tab_chat:
    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    if prompt := st.chat_input("اكتب رسالتك أو أمرك هنا..."):
        clean_prompt = prompt.strip()
        st.session_state.messages.append({"role": "user", "content": clean_prompt})
        with st.chat_message("user"):
            st.markdown(clean_prompt)

        with st.chat_message("assistant"):
            with st.spinner("جاري التنفيذ والبحث والتطوير والتعلّم..."):
                try:
                    internal_out = console.execute_command(clean_prompt)
                except Exception as exc:
                    internal_out = {
                        "command": clean_prompt,
                        "action": "resilient_fallback",
                        "mode": "mock",
                        "fallback_error": str(exc)[:180],
                    }

                web_results: list[dict[str, str]] | None = None
                if should_search_web(clean_prompt):
                    web_results = search_web_free(clean_prompt, max_results=4)

                target_evo_file = should_evolve_file(clean_prompt)
                clean_key = _clean_single_line(api_key_input)
                clean_base = _clean_base_url(base_url_input, default_url)
                clean_model = _clean_single_line(model_input) or default_model

                if clean_key:
                    try:
                        if target_evo_file:
                            reply = execute_self_evolution_flow(
                                target_file=target_evo_file,
                                user_instruction=clean_prompt,
                                provider=provider_choice,
                                api_key=clean_key,
                                base_url=clean_base,
                                model_name=clean_model,
                                web_results=web_results,
                            )
                        else:
                            reply = call_free_provider_llm(
                                user_message=clean_prompt,
                                internal_out=internal_out,
                                history=st.session_state.messages[:-1],
                                provider=provider_choice,
                                api_key=clean_key,
                                base_url=clean_base,
                                model_name=clean_model,
                                web_results=web_results,
                            )
                    except urllib.error.HTTPError as http_err:
                        err_msg = http_err.read().decode("utf-8", errors="ignore")
                        reply = (
                            f"⚠️ خطأ من المزود (`{http_err.code}`): `{err_msg[:180]}`\n\n"
                            + build_smart_mock_reply(
                                clean_prompt, internal_out, st.session_state.messages[:-1], web_results
                            )
                        )
                    except Exception as exc:
                        reply = (
                            f"⚠️ تعذّر الاتصال بالمزود (`{exc}`).\n\n"
                            + build_smart_mock_reply(
                                clean_prompt, internal_out, st.session_state.messages[:-1], web_results
                            )
                        )
                else:
                    reply = build_smart_mock_reply(
                        clean_prompt, internal_out, st.session_state.messages[:-1], web_results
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

with tab_learning:
    st.subheader("🧠 المهارات المتعلَّمة وسجل الدروس")
    mem = learning_engine.load_memory()
    skills = mem.get("skills_index", [])
    lessons = mem.get("lessons", [])
    outcomes = mem.get("tool_outcomes", {})

    m1, m2 = st.columns(2)
    m1.metric("المهارات المكتسبة", len(skills))
    m2.metric("الدروس المسجلة", len(lessons))

    if outcomes:
        st.markdown("### 🛠️ أداء الأدوات والمزودات")
        st.dataframe(
            [
                {
                    "الأداة / المزود": tool,
                    "نجاح": stats.get("success", 0),
                    "فشل": stats.get("failure", 0),
                }
                for tool, stats in outcomes.items()
            ],
            use_container_width=True,
            hide_index=True,
        )

    if skills:
        st.markdown("### ⚡ فهرس المهارات")
        st.dataframe(
            [
                {
                    "الدالة": s.get("name", "-"),
                    "الملف": s.get("file", "geolink_evolved_skills.py"),
                    "الخلاصة": s.get("summary", "-"),
                }
                for s in reversed(skills[-15:])
            ],
            use_container_width=True,
            hide_index=True,
        )

    if lessons:
        with st.expander("📘 آخر الدروس المستفادة"):
            st.json(lessons[-8:])
