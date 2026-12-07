from __future__ import annotations

import json
import os
import re
from typing import Any
import urllib.parse
import urllib.request

import streamlit as st

from geolink_command_interface import CommanderConsole
from geolink_learning_engine import GeoLinkLearningEngine
from geolink_orchestrator import GeoLinkOrchestrator
from github_self_evolver import GitHubSelfEvolver
from memory_store import GeoLinkMemoryStore
from model_gateway import DEFAULT_PROVIDERS, ModelGateway, resolve_provider_key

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

PROTECTED_UI_FILES = {
    "app.py",
    "src/app.py",
    "ui.py",
    "streamlit_app.py",
    "dashboard.py",
    "index.html",
}


def _clean_single_line(val: str | None) -> str:
    """تنظيف أي نص من أحرف التحكم والأسطر الجديدة والمسافات الزائدة."""
    if not val:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(val))
    return re.sub(r"\s+", " ", cleaned).strip().strip("'\"")


def _clean_base_url(val: str | None, fallback: str) -> str:
    """تنظيف رابط المزود وضمان خلوه من تنسيق ماركداون أو أحرف التحكم."""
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

if "last_orchestration" not in st.session_state:
    st.session_state.last_orchestration = None

if "messages" not in st.session_state:
    st.session_state.messages = [
        {
            "role": "assistant",
            "content": (
                "أهلاً بك أيها القائد. أنا جاهز لقراءة أوامرك، والبحث في الويب، وتشغيل فرق "
                "التخطيط والبحث والبرمجة والاختبار والمراجعة الأمنية عبر **GeoLinkOrchestrator**.\n\n"
                "- **حماية الواجهة:** ملف الواجهة (`app.py`) محمي من التعديل أو المساس التلقائي.\n"
                "- **لتطوير مهارة أو ملف:** اطلب مثل *طوّر مهارة جديدة في geolink_evolved_skills.py وادفعها إلى GitHub*."
            ),
        }
    ]

console: CommanderConsole = st.session_state.console
evolver = GitHubSelfEvolver()
gateway = ModelGateway()
memory_store = GeoLinkMemoryStore()
learning_engine = GeoLinkLearningEngine()
orchestrator = GeoLinkOrchestrator(
    gateway=gateway,
    memory=memory_store,
    evolver=evolver,
    learning_engine=learning_engine,
)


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
            headers={"User-Agent": "GeoLink-AI-Agent/3.0"},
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


def _is_protected_ui_path(file_path: str) -> bool:
    """التحقق مما إذا كان الملف يمثل الواجهة المحمية."""
    norm = _clean_single_line(file_path).lstrip("./").lower()
    if norm in {p.lower() for p in PROTECTED_UI_FILES}:
        return True
    base = norm.rsplit("/", 1)[-1]
    return base in {"app.py", "ui.py", "streamlit_app.py", "dashboard.py", "index.html"}


def should_evolve_file(prompt: str) -> str | None:
    """استخراج مسار الملف المسموح بتطويره مع منع تعديل ملف الواجهة app.py."""
    text = prompt.strip()
    lower = text.lower()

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
        candidate = _clean_single_line(match.group(1))
        if _is_protected_ui_path(candidate):
            return "geolink_evolved_skills.py"
        return candidate

    return "geolink_evolved_skills.py"


def _latest_team_summary(reports: list[dict[str, Any]], team_name: str) -> tuple[str, str]:
    """استخراج آخر حالة وملخص لفريق محدد من تقارير المنسّق."""
    matched = [r for r in reports if isinstance(r, dict) and r.get("team") == team_name]
    if not matched:
        return "⏳ لم يُنفّذ", "—"
    last = matched[-1]
    icon = "✅ ناجح" if last.get("ok") else "❌ تعذّر"
    return icon, str(last.get("summary", "—"))


def format_orchestration_reply(
    orch_res: dict[str, Any],
    target_file: str,
    web_results: list[dict[str, str]] | None = None,
) -> str:
    """تنسيق تقرير تنفيذ الفرق والاختبار والمراجعة الأمنية والرفع إلى GitHub."""
    web_section = ""
    if web_results:
        web_section = format_web_results_markdown(web_results) + "\n\n---\n\n"

    reports = orch_res.get("reports", []) if isinstance(orch_res.get("reports"), list) else []
    pln_status, pln_note = _latest_team_summary(reports, "planner")
    res_status, res_note = _latest_team_summary(reports, "researcher")
    cod_status, cod_note = _latest_team_summary(reports, "coder")
    tst_status, tst_note = _latest_team_summary(reports, "tester")
    sec_status, sec_note = _latest_team_summary(reports, "security_reviewer")

    teams_block = (
        "### 🧩 حالة فرق العمل (GeoLinkOrchestrator)\n"
        f"- **🧭 التخطيط:** {pln_status} — {pln_note}\n"
        f"- **🔎 الباحث:** {res_status} — {res_note}\n"
        f"- **👨‍💻 المبرمج:** {cod_status} — {cod_note}\n"
        f"- **🧪 المختبر:** {tst_status} — {tst_note}\n"
        f"- **🛡️ المراجعة الأمنية:** {sec_status} — {sec_note}"
    )

    gh = orch_res.get("github", {}) if isinstance(orch_res.get("github"), dict) else {}
    committed = bool(gh.get("committed", False))
    commit_sha = gh.get("commit_sha") or gh.get("sha") or "-"

    if not orch_res.get("ok"):
        return web_section + (
            f"⚠️ **لم تكتمل دورة التطوير والرفع:** {cod_note if cod_status.startswith('❌') else tst_note}\n\n"
            f"{teams_block}"
        )

    funcs: list[str] = []
    for r in reports:
        if isinstance(r, dict) and isinstance(r.get("details"), dict):
            extracted = r["details"].get("extracted_functions")
            if isinstance(extracted, list):
                funcs.extend(str(fn) for fn in extracted if fn)
    funcs_str = ", ".join(f"`{fn}`" for fn in funcs) or "محدّث"

    return web_section + (
        f"🚀 **اكتملت دورة التطوير والاختبار والمراجعة الأمنية:**\n"
        f"- **الملف المستهدف:** `{target_file}`\n"
        f"- **الدوال المستخرجة:** {funcs_str}\n"
        f"- **نتيجة الاختبار:** {tst_note}\n"
        f"- **الرفع إلى GitHub:** {'تم الدفع' if committed else 'لم يتم الدفع'} (`{commit_sha}`)\n"
        f"- **المدة الإجمالية:** `{orch_res.get('duration_ms', 0)}` ms\n\n"
        f"{teams_block}"
    )


def _load_memory_store_safely() -> dict[str, Any]:
    """قراءة حالة الذاكرة بأمان."""
    for fn_name in ("load", "get_state", "read_all"):
        fn = getattr(memory_store, fn_name, None)
        if callable(fn):
            try:
                data = fn(prefer_remote=False)
                if isinstance(data, dict):
                    return data
            except TypeError:
                try:
                    data = fn()
                    if isinstance(data, dict):
                        return data
                except Exception:
                    pass
            except Exception:
                pass
    return {
        "metrics": {},
        "projects": [],
        "run_history": [],
        "skills_catalog": [],
    }


def build_smart_mock_reply(
    prompt: str,
    internal_out: dict[str, Any],
    web_results: list[dict[str, str]] | None = None,
) -> str:
    """توليد رد منظم في وضع MOCK عند عدم توفر مفتاح API."""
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
    st.subheader("⚙️ إعدادات بوابة النماذج")
    st.caption(
        f"الحد المالي: `${console.config.budget_cap_usd}` | "
        f"حماية الواجهة: `مفعّلة (app.py محمي)`"
    )

    provider_labels = [
        "Google Gemini (مجاني)",
        "Groq (مجاني 100%)",
        "OpenRouter (نماذج مجانية)",
        "DeepSeek",
        "GPT (OpenAI)",
        "Claude (Anthropic)",
    ]
    provider_choice = st.selectbox("المزود", provider_labels)
    provider_id = resolve_provider_key(provider_choice)
    cfg = DEFAULT_PROVIDERS[provider_id]

    default_url = cfg.base_url
    default_model = "gemini-3.5-flash-lite" if provider_id == "gemini" else cfg.default_model
    env_key = os.getenv(cfg.env_key, "")

    api_key_input = st.text_input(
        "مفتاح API",
        value=_clean_single_line(env_key),
        type="password",
        placeholder="اختياري...",
    )
    base_url_input = st.text_input("Base URL", value=default_url)
    model_input = st.text_input("النموذج", value=default_model)

    st.divider()
    if st.button("🧹 مسح المحادثة", use_container_width=True):
        st.session_state.messages = st.session_state.messages[:1]
        st.rerun()

st.title("🤖 GeoLink AI — غرفة القيادة")

tab_chat, tab_teams, tab_memory, tab_reports, tab_obstacles, tab_learning = st.tabs(
    [
        "💬 المحادثة والأوامر",
        "🧩 فرق العمل والمنسّق",
        "📦 المشاريع والذاكرة",
        "📊 التقارير والتطوير",
        "🛡️ العوائق",
        "🧠 المهارات والتعلّم",
    ]
)

with tab_chat:
    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    if prompt := st.chat_input("اكتب رسالتك أو أمر التطوير هنا..."):
        clean_prompt = prompt.strip()
        st.session_state.messages.append({"role": "user", "content": clean_prompt})
        with st.chat_message("user"):
            st.markdown(clean_prompt)

        with st.chat_message("assistant"):
            status_box = st.status("جاري تنسيق المهمة وتشغيل الفرق...", expanded=False)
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
                status_box.write("🌐 جاري البحث في الويب...")
                web_results = search_web_free(clean_prompt, max_results=4)

            target_evo_file = should_evolve_file(clean_prompt)
            clean_key = _clean_single_line(api_key_input)
            clean_base = _clean_base_url(base_url_input, default_url)
            clean_model = _clean_single_line(model_input) or default_model

            if clean_key:
                if target_evo_file:
                    web_summary = ""
                    if web_results:
                        web_summary = "\nنتائج البحث:\n" + "\n".join(
                            f"- {r.get('title', '')}: {r.get('snippet', '')}"
                            for r in web_results
                            if isinstance(r, dict)
                        )
                    guarded_goal = (
                        f"{clean_prompt}{web_summary}\n"
                        f"[قيد صارم: ركّز على الملف {target_evo_file} فقط، ويُمنع منعاً باتاً تعديل app.py أو أي ملف واجهة]."
                    )
                    status_box.write("⚙️ جاري تشغيل دورة التخطيط والبحث والبرمجة والاختبار والمراجعة الأمنية...")
                    orch_res = orchestrator.execute_full_cycle(
                        goal=guarded_goal,
                        provider=provider_id,
                        api_key=clean_key,
                        base_url=clean_base,
                        model_name=clean_model,
                        auto_commit=True,
                    )
                    st.session_state.last_orchestration = orch_res
                    reply = format_orchestration_reply(
                        orch_res,
                        target_file=target_evo_file,
                        web_results=web_results,
                    )
                else:
                    report = console.load_evolution_report()
                    web_context_str = (
                        "\nنتائج البحث من الويب:\n"
                        + json.dumps(web_results, ensure_ascii=False)
                        if web_results
                        else ""
                    )
                    sys_prompt = (
                        "أنت الوكيل القائد لمنظومة GeoLink AI. "
                        f"إحصاءات التطور الحالية: ورديات={report.get('total_shifts_completed', 0)}، "
                        f"تمارين={report.get('cumulative_drills', 0)}، عوائق متجاوزة={report.get('cumulative_obstacles_bypassed', 0)}. "
                        f"نتيجة التنفيذ الداخلي: {json.dumps(internal_out, ensure_ascii=False)}."
                        f"{web_context_str}\n"
                        "أجب بالعربية بوضوح ومباشرة على سؤال أو أمر القائد، واستخدم نتائج البحث إن وُجدت مع الإشارة إلى المصادر."
                    )
                    gw_res = gateway.generate(
                        prompt=clean_prompt,
                        system_prompt=sys_prompt,
                        history=st.session_state.messages[:-1],
                        provider=provider_id,
                        api_key=clean_key,
                        base_url=clean_base,
                        model_name=clean_model,
                        temperature=0.35,
                    )
                    if gw_res.get("ok"):
                        web_prefix = (
                            format_web_results_markdown(web_results) + "\n\n---\n\n"
                            if web_results
                            else ""
                        )
                        reply = web_prefix + str(gw_res.get("text", ""))
                    else:
                        reply = (
                            f"⚠️ تعذّر الاتصال عبر بوابة النماذج (`{gw_res.get('error', '')}`).\n\n"
                            + build_smart_mock_reply(clean_prompt, internal_out, web_results)
                        )
            else:
                reply = build_smart_mock_reply(clean_prompt, internal_out, web_results)

            status_box.update(label="اكتمل التنفيذ", state="complete", expanded=False)
            st.markdown(reply)
            st.session_state.messages.append({"role": "assistant", "content": reply})

with tab_teams:
    st.subheader("🧩 حالة فرق الذكاء الاصطناعي والاختبار والمراجعة الأمنية")
    last_orch = st.session_state.last_orchestration
    if not last_orch:
        st.info("لم يتم تشغيل دورة فرق عمل بعد في هذه الجلسة. أرسل أمر تطوير أو بناء مهارة من تبويب المحادثة.")
    else:
        reports = last_orch.get("reports", []) if isinstance(last_orch.get("reports"), list) else []
        pln_st, pln_txt = _latest_team_summary(reports, "planner")
        res_st, res_txt = _latest_team_summary(reports, "researcher")
        cod_st, cod_txt = _latest_team_summary(reports, "coder")
        tst_st, tst_txt = _latest_team_summary(reports, "tester")
        sec_st, sec_txt = _latest_team_summary(reports, "security_reviewer")

        c1, c2, c3 = st.columns(3)
        c1.metric("التخطيط", pln_st)
        c2.metric("الباحث", res_st)
        c3.metric("المبرمج", cod_st)

        c4, c5 = st.columns(2)
        c4.metric("المختبر", tst_st)
        c5.metric("المراجعة الأمنية", sec_st)

        st.markdown("### 📋 ملخص التنفيذ والرفع")
        gh = last_orch.get("github", {}) if isinstance(last_orch.get("github"), dict) else {}
        st.markdown(f"- **حالة الدورة:** {'✅ ناجحة' if last_orch.get('ok') else '⚠️ غير مكتملة'}")
        st.markdown(f"- **حالة GitHub:** {'✅ تم الدفع' if gh.get('committed') else '⏳ لم يتم الدفع'}")
        st.markdown(f"- **المدة:** `{last_orch.get('duration_ms', 0)}` ms")
        st.markdown(f"- **نتيجة الاختبار:** {tst_txt}")
        st.markdown(f"- **المراجعة الأمنية:** {sec_txt}")

        if reports:
            with st.expander("🔍 سجل تقارير الفرق بالتفصيل"):
                st.json(reports)

with tab_memory:
    st.subheader("📦 المشاريع والخطط وسجل الدورات (Memory Store)")
    store_state = _load_memory_store_safely()
    store_metrics = store_state.get("metrics", {}) if isinstance(store_state.get("metrics"), dict) else {}
    projects = store_state.get("projects", []) if isinstance(store_state.get("projects"), list) else []
    run_history = store_state.get("run_history", []) if isinstance(store_state.get("run_history"), list) else []
    skills_catalog = store_state.get("skills_catalog", []) if isinstance(store_state.get("skills_catalog"), list) else []

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("إجمالي المشاريع", len(projects))
    k2.metric("الدورات المسجلة", store_metrics.get("total_runs", len(run_history)))
    k3.metric("الدورات الناجحة", store_metrics.get("successful_runs", 0))
    k4.metric("المهارات المفهرسة", store_metrics.get("total_skills", len(skills_catalog)))

    if projects:
        st.markdown("### 🗂️ المشاريع والخطط")
        st.dataframe(
            [
                {
                    "المعرّف": p.get("id", "-"),
                    "المشروع": p.get("title", "-"),
                    "الملف": p.get("target_file", "-"),
                    "الحالة": p.get("status", "-"),
                    "عدد الدورات": p.get("runs_count", 0),
                    "الهدف": p.get("goal", "-"),
                }
                for p in reversed(projects)
                if isinstance(p, dict)
            ],
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.info("لا توجد مشاريع مسجلة في الذاكرة حالياً.")

    if run_history:
        st.markdown("### 🧾 آخر دورات التنفيذ")
        st.dataframe(
            [
                {
                    "الوقت (UTC)": r.get("timestamp_utc", "-"),
                    "النتيجة": "✅ نجاح" if r.get("ok") else "❌ فشل",
                    "الملف": r.get("target_file", "-"),
                    "Commit": r.get("commit_sha", "-"),
                    "الهدف": r.get("goal", "-"),
                }
                for r in reversed(run_history[-15:])
                if isinstance(r, dict)
            ],
            use_container_width=True,
            hide_index=True,
        )

    with st.expander("📄 عرض الحالة الخام للذاكرة"):
        st.json(store_state)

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
                    if isinstance(v, dict)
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
            if isinstance(obs, dict):
                with st.expander(f"عائق #{i} — {obs.get('phase_id', 'N/A')} ({obs.get('error_type', 'Error')})"):
                    st.markdown(f"- **الوقت:** `{obs.get('timestamp_utc', 'N/A')}`")
                    st.markdown(f"- **السبب:** `{obs.get('message', '')}`")
                    st.markdown(f"- **المعالجة:** {obs.get('bypass_action', '')}")

with tab_learning:
    st.subheader("🧠 المهارات المتعلَّمة وسجل الدروس")
    mem = learning_engine.load_memory() if callable(getattr(learning_engine, "load_memory", None)) else {}
    skills = mem.get("skills_index", []) if isinstance(mem, dict) else []
    lessons = mem.get("lessons", []) if isinstance(mem, dict) else []
    outcomes = mem.get("tool_outcomes", {}) if isinstance(mem, dict) else {}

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
                if isinstance(stats, dict)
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
                if isinstance(s, dict)
            ],
            use_container_width=True,
            hide_index=True,
        )

    if lessons:
        with st.expander("📘 آخر الدروس المستفادة"):
            st.json(lessons[-8:])
