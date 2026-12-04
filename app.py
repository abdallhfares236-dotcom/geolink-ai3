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

# بطاقة حالة سريعة لعدد المهارات المتعلَّمة في أعلى غرفة القيادة
learned_skills_count = len(getattr(learning_engine, "learned_skills", []))
col1, col2, col3 = st.columns(3)
with col1:
    st.metric(label="المهارات المتعلَّمة", value=learned_skills_count)
with col2:
    st.metric(label="حالة النظام", value="متصل ومستعد")
with col3:
    st.metric(label="مستودع GitHub", value="متزامن")

st.divider()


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

    pure_advice_starts = ("اقترح", "ما رأيك", "اشرح", "لماذا", "كيف")
    if lower.startswith(pure_advice_starts) and "طوّر ملف" not in lower and "عدل ملف" not in lower:
        return None

    return None