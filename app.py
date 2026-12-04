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

# بطاقة حالة سريعة لعدد المهارات المتعلَّمة في أعلى غرفة القيادة
try:
    skills_count = len(learning_engine.get_learned_skills())
except Exception:
    skills_count = 0

col1, col2, col3 = st.columns(3)
with col2:
    st.metric(label="المهارات المتعلَّمة", value=skills_count)
st.markdown("---")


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
    q = prompt.strip()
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
    return q or prompt.strip()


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
                        "title": str(item.get("title", "")).strip(),
                        "url": str(item.get("href", "")).strip(),
                        "snippet": str(item.get("body", "")).strip(),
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
            headers={"User-Agent": "GeoLink-AI-Agent/1.0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        if data.get("AbstractText"):
            results.append(
                {
                    "title": str(data.get("Heading") or cleaned).strip(),
                    "url": str(data.get("AbstractURL") or "https://duckduckgo.com").strip(),
                    "snippet": str(data.get("AbstractText")).strip(),
                }
            )

        for topic in data.get("RelatedTopics", [])[:max_results]:
            if isinstance(topic, dict) and topic.get("Text"):
                txt = str(topic.get("Text")).strip()
                results.append(
                    {
                        "title": txt[:80],
                        "url": str(topic.get("FirstURL") or "https://duckduckgo.com").strip(),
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
        "تعلّم",
        "تعلم",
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
        return match.group(1).strip()

    return "geolink_evolved_skills.py"


def call_free_provider_llm(
    user_message: str,
    internal_out: dict[str, Any],
    history: list[dict[str, str]],
    provider: str,
    api_key: str,
    base_url: str,
    model_name: str,
):
    pass