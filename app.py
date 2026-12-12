from __future__ import annotations

import ast
import base64
from datetime import datetime, timezone
import html
import json
import math
import os
import re
import time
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
    page_title="GeoLink AI | غرفة القيادة وتطوير البنية",
    page_icon="🤖",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .main .block-container {
        direction: rtl;
        text-align: right;
        max-width: 1200px;
        padding-top: 1.1rem;
    }
    .stChatMessage {
        direction: rtl;
        text-align: right;
        border-radius: 14px;
    }
    [data-testid="stSidebar"] {
        direction: rtl;
        text-align: right;
    }
    [data-testid="stMetric"] {
        direction: rtl;
        text-align: right;
        background: rgba(128, 128, 128, 0.06);
        padding: 10px 14px;
        border-radius: 12px;
    }
    .geolink-status-bar {
        padding: 10px 14px;
        border-radius: 12px;
        border: 1px solid rgba(128, 128, 128, 0.25);
        background: rgba(128, 128, 128, 0.06);
        margin-bottom: 12px;
        font-size: 0.92rem;
    }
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

CHAT_HISTORY_PATH = os.path.join("state", "chat_history.json")
PLATFORM_MEMORY_PATH = os.path.join("state", "platform_memory.json")
MEDIA_OUTPUT_DIR = os.path.join("state", "generated_media")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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


def _is_protected_ui_path(file_path: str) -> bool:
    """التحقق مما إذا كان الملف يمثل الواجهة المحمية."""
    norm = _clean_single_line(file_path).lstrip("./").lower()
    if norm in {p.lower() for p in PROTECTED_UI_FILES}:
        return True
    base = norm.rsplit("/", 1)[-1]
    return base in {"app.py", "ui.py", "streamlit_app.py", "dashboard.py", "index.html"}


def _read_json_file(path: str, fallback: Any) -> Any:
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read().strip()
                if raw:
                    return json.loads(raw)
    except Exception:
        pass
    return fallback


def _write_json_file(path: str, payload: Any) -> bool:
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
        return True
    except Exception:
        return False


def _default_welcome_message() -> dict[str, Any]:
    return {
        "role": "assistant",
        "timestamp_utc": _utc_now(),
        "mode_label": "تهيئة",
        "content": (
            "أهلاً بك أيها القائد في واجهة **GeoLink AI** لتطوير البنية والمحادثة.\n\n"
            "- **تطوير البنية من المحادثة:** اطلب إضافة مهارة، تنقية ملف، أو دمج دوال وسينفّذها المنسّق ويختبرها ويدفعها إلى GitHub.\n"
            "- **فصل الأوضاع:** تحكم بوضوح بين **الشراكة مع Gemini** و**العمل بدونه (محلي / احتياطي)**.\n"
            "- **الوسائط والخرائط:** استقبل الصور والإحداثيات/الخرائط، وولّد مخططات أو مقاطع محاكاة وخرائط تفاعلية.\n"
            "- **حماية الواجهة:** ملف `app.py` محمي بالكامل من التعديل التلقائي."
        ),
    }


def _load_sessions_from_disk() -> list[dict[str, Any]]:
    """تحميل سجل الجلسات من state/chat_history.json مع دعم الصيغ السابقة."""
    raw = _read_json_file(CHAT_HISTORY_PATH, None)
    if isinstance(raw, dict) and isinstance(raw.get("sessions"), list) and raw["sessions"]:
        cleaned_sessions: list[dict[str, Any]] = []
        for idx, sess in enumerate(raw["sessions"]):
            if not isinstance(sess, dict):
                continue
            msgs = sess.get("messages")
            if not isinstance(msgs, list) or not msgs:
                msgs = [_default_welcome_message()]
            cleaned_sessions.append(
                {
                    "id": str(sess.get("id") or f"session_{idx + 1}"),
                    "title": str(sess.get("title") or f"جلسة #{idx + 1}"),
                    "created_utc": str(sess.get("created_utc") or _utc_now()),
                    "messages": msgs,
                }
            )
        if cleaned_sessions:
            return cleaned_sessions

    if isinstance(raw, list) and raw:
        converted = [
            m
            for m in raw
            if isinstance(m, dict) and "role" in m and "content" in m
        ]
        if converted:
            return [
                {
                    "id": "session_legacy",
                    "title": "المحادثة السابقة",
                    "created_utc": _utc_now(),
                    "messages": converted,
                }
            ]

    return [
        {
            "id": "session_1",
            "title": "جلسة تطوير البنية",
            "created_utc": _utc_now(),
            "messages": [_default_welcome_message()],
        }
    ]


def _persist_sessions_to_disk(sessions: list[dict[str, Any]], active_id: str) -> None:
    """حفظ سجل الجلسات في state/chat_history.json مع نافذة آمنة لمنع التضخم."""
    trimmed: list[dict[str, Any]] = []
    for sess in sessions[-25:]:
        msgs = sess.get("messages") if isinstance(sess.get("messages"), list) else []
        safe_msgs: list[dict[str, Any]] = []
        for m in msgs[-100:]:
            if not isinstance(m, dict):
                continue
            safe_msgs.append(
                {
                    "role": str(m.get("role") or "user"),
                    "content": str(m.get("content") or ""),
                    "timestamp_utc": str(m.get("timestamp_utc") or _utc_now()),
                    "mode_label": str(m.get("mode_label") or ""),
                    "geo_points": m.get("geo_points") if isinstance(m.get("geo_points"), list) else [],
                    "image_path": str(m.get("image_path") or ""),
                    "video_path": str(m.get("video_path") or ""),
                }
            )
        trimmed.append(
            {
                "id": str(sess.get("id") or "session_1"),
                "title": str(sess.get("title") or "جلسة محادثة")[:70],
                "created_utc": str(sess.get("created_utc") or _utc_now()),
                "messages": safe_msgs or [_default_welcome_message()],
            }
        )
    _write_json_file(
        CHAT_HISTORY_PATH,
        {
            "updated_utc": _utc_now(),
            "active_session_id": active_id,
            "sessions": trimmed,
        },
    )


def _sync_checkpoint_to_memory(
    mode_used: str,
    last_topic: str,
    nightly_active: bool | None = None,
) -> dict[str, Any]:
    """تحديث نقطة التوقف checkpoint في state/platform_memory.json دون المساس بـ app.py."""
    mem = _read_json_file(PLATFORM_MEMORY_PATH, {})
    if not isinstance(mem, dict):
        mem = {}
    prev_cp = mem.get("checkpoint") if isinstance(mem.get("checkpoint"), dict) else {}
    cycle_num = int(prev_cp.get("last_completed_cycle") or 0) + 1
    current_nightly = (
        bool(nightly_active)
        if nightly_active is not None
        else bool(prev_cp.get("nightly_loop_enabled", False))
    )
    cp = {
        "last_completed_cycle": cycle_num,
        "updated_utc": _utc_now(),
        "partner_mode": mode_used,
        "last_topic": _clean_single_line(last_topic)[:140] or "تطوير بنية ومحادثة",
        "nightly_loop_enabled": current_nightly,
        "protected_ui_untouched": True,
        "sync_github": True,
    }
    mem["checkpoint"] = cp
    mem["last_ui_sync_utc"] = _utc_now()
    _write_json_file(PLATFORM_MEMORY_PATH, mem)
    return cp


def _session_to_markdown(session: dict[str, Any]) -> str:
    lines = [
        f"# {session.get('title', 'جلسة GeoLink AI')}",
        f"- **المعرّف:** `{session.get('id', '')}`",
        f"- **تاريخ الإنشاء (UTC):** `{session.get('created_utc', '')}`",
        "",
        "---",
        "",
    ]
    for m in session.get("messages", []):
        if not isinstance(m, dict):
            continue
        role_ar = "القائد" if m.get("role") == "user" else "GeoLink AI"
        mode_str = f" ({m.get('mode_label')})" if m.get("mode_label") else ""
        lines.append(f"### {role_ar}{mode_str}")
        lines.append(str(m.get("content", "")))
        lines.append("")
    return "\n".join(lines)


def _build_nightly_workflow_yaml() -> str:
    return """name: GeoLink Nightly Evolution & Memory Sync

on:
  schedule:
    - cron: "0 0 * * *"
  workflow_dispatch:

concurrency:
  group: geolink-nightly-loop
  cancel-in-progress: false

permissions:
  contents: write

jobs:
  nightly-evolve:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout repository
        uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.11"

      - name: Install dependencies
        run: |
          python -m pip install --upgrade pip
          if [ -f requirements.txt ]; then pip install -r requirements.txt; fi

      - name: Guard protected UI and run evolution check
        env:
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
        run: |
          python - <<'PY'
          import ast, os
          if os.path.exists("geolink_evolved_skills.py"):
              with open("geolink_evolved_skills.py", "r", encoding="utf-8") as f:
                  ast.parse(f.read())
          with open("app.py", "r", encoding="utf-8") as f:
              ast.parse(f.read())
          print("AST syntax checks passed.")
          PY

      - name: Commit and push state updates
        run: |
          git config user.name "GeoLink Nightly Bot"
          git config user.email "geolink-bot@users.noreply.github.com"
          git add state/ geolink_evolved_skills.py 2>/dev/null || git add state/
          if ! git diff --staged --quiet; then
            git commit -m "chore(nightly): sync memory checkpoint and evolved skills"
            git push
          else
            echo "No state changes to commit."
          fi
"""


# تهيئة الجلسات والخدمات
if "console" not in st.session_state:
    st.session_state.console = CommanderConsole()

if "last_orchestration" not in st.session_state:
    st.session_state.last_orchestration = None

if "sessions" not in st.session_state:
    st.session_state.sessions = _load_sessions_from_disk()

if "active_session_id" not in st.session_state:
    disk_data = _read_json_file(CHAT_HISTORY_PATH, {})
    candidate_id = disk_data.get("active_session_id") if isinstance(disk_data, dict) else None
    valid_ids = {s["id"] for s in st.session_state.sessions}
    st.session_state.active_session_id = (
        candidate_id if candidate_id in valid_ids else st.session_state.sessions[0]["id"]
    )

if "nightly_enabled" not in st.session_state:
    disk_mem = _read_json_file(PLATFORM_MEMORY_PATH, {})
    cp_init = disk_mem.get("checkpoint", {}) if isinstance(disk_mem, dict) else {}
    st.session_state.nightly_enabled = bool(cp_init.get("nightly_loop_enabled", False))

if "pending_quick_prompt" not in st.session_state:
    st.session_state.pending_quick_prompt = ""


def _get_active_session() -> dict[str, Any]:
    for s in st.session_state.sessions:
        if s["id"] == st.session_state.active_session_id:
            return s
    st.session_state.active_session_id = st.session_state.sessions[0]["id"]
    return st.session_state.sessions[0]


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
        with urllib.request.urlopen(req, timeout=12) as resp:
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
        return "🌐 **البحث في الويب:** لا توجد نتائج متاحة حالياً أو الاتصال غير متوفر."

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


def should_evolve_file(prompt: str, forced_target: str | None = None) -> str | None:
    """استخراج مسار الملف المسموح بتطويره مع منع تعديل ملف الواجهة app.py."""
    if forced_target and forced_target != "تلقائي من الرسالة":
        cand = _clean_single_line(forced_target)
        return "geolink_evolved_skills.py" if _is_protected_ui_path(cand) else cand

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


def _parse_geo_points(raw_text: str) -> list[dict[str, Any]]:
    """استخراج نقاط إحداثيات (lat, lon) من نص أو GeoJSON أو CSV."""
    txt = (raw_text or "").strip()
    if not txt:
        return []
    points: list[dict[str, Any]] = []

    try:
        parsed = json.loads(txt)
        if isinstance(parsed, dict) and parsed.get("type") == "FeatureCollection":
            for idx, feat in enumerate(parsed.get("features", []), start=1):
                if not isinstance(feat, dict):
                    continue
                geom = feat.get("geometry") or {}
                coords = geom.get("coordinates") or []
                if isinstance(coords, (list, tuple)) and len(coords) >= 2:
                    lon = float(coords[0])
                    lat = float(coords[1])
                    if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                        props = feat.get("properties") or {}
                        points.append(
                            {
                                "name": str(props.get("name") or f"نقطة {idx}"),
                                "lat": lat,
                                "lon": lon,
                                "risk": str(props.get("risk") or "متوسط"),
                            }
                        )
    except Exception:
        pass

    if points:
        return points

    for idx, line in enumerate(txt.splitlines(), start=1):
        nums = re.findall(r"[-+]?\d+(?:\.\d+)?", line)
        if len(nums) >= 2:
            try:
                a = float(nums[0])
                b = float(nums[1])
                if -90.0 <= a <= 90.0 and -180.0 <= b <= 180.0:
                    label = re.sub(r"[-+]?\d+(?:\.\d+)?[,:\s|]+", "", line).strip() or f"موقع {idx}"
                    points.append({"name": label[:40], "lat": a, "lon": b, "risk": "مرصود"})
            except ValueError:
                continue

    return points


def _render_geo_map(points: list[dict[str, Any]]) -> None:
    """عرض خريطة تفاعلية عبر Folium إن توفر، أو st.map كبديل مضمون."""
    if not points:
        return
    avg_lat = sum(p["lat"] for p in points) / len(points)
    avg_lon = sum(p["lon"] for p in points) / len(points)

    try:
        import folium  # type: ignore
        from streamlit_folium import st_folium  # type: ignore

        fmap = folium.Map(location=[avg_lat, avg_lon], zoom_start=11, control_scale=True)
        for pt in points:
            folium.Marker(
                location=[pt["lat"], pt["lon"]],
                popup=f"{pt['name']} ({pt.get('risk', '')})",
                tooltip=pt["name"],
            ).add_to(fmap)
        st_folium(fmap, height=300, use_container_width=True)
        return
    except Exception:
        pass

    st.map([{"lat": p["lat"], "lon": p["lon"]} for p in points], zoom=10)


def _wants_media_generation(prompt: str) -> tuple[bool, bool, bool]:
    """تحديد رغبة المستخدم في توليد صورة، فيديو، أو خريطة."""
    low = prompt.lower()
    want_img = any(k in low for k in ("ولّد صورة", "ولد صورة", "ارسم", "مخطط", "صورة توضيحية", "generate image"))
    want_vid = any(k in low for k in ("ولّد فيديو", "ولد فيديو", "مقطع", "محاكاة مرئية", "فيديو", "generate video"))
    want_map = any(k in low for k in ("خريطة", "إحداثيات", "احداثيات", "موقع جغرافي", "map", "geojson"))
    return want_img, want_vid, want_map


def _generate_diagram_png(prompt: str, geo_points: list[dict[str, Any]]) -> str:
    """توليد مخطط/صورة PNG وحفظها في state/generated_media."""
    os.makedirs(MEDIA_OUTPUT_DIR, exist_ok=True)
    fname = f"geolink_card_{int(time.time())}.png"
    out_path = os.path.join(MEDIA_OUTPUT_DIR, fname)

    try:
        from PIL import Image, ImageDraw  # type: ignore

        img = Image.new("RGB", (960, 480), color=(18, 26, 42))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([24, 24, 936, 456], radius=24, outline=(56, 189, 248), width=3, fill=(24, 35, 56))
        draw.text((54, 52), "GeoLink AI — Architecture & Spatial Brief", fill=(224, 242, 254))
        short_prompt = _clean_single_line(prompt)[:90]
        draw.text((54, 96), f"Focus: {short_prompt}", fill=(148, 163, 184))

        for i in range(6):
            x0 = 60 + i * 140
            bar_h = 65 + ((i * 37) % 140)
            draw.rounded_rectangle(
                [x0, 390 - bar_h, x0 + 85, 390],
                radius=10,
                fill=(34, 197, 94) if i % 2 == 0 else (56, 189, 248),
            )
            draw.text((x0 + 12, 402), f"N{i + 1}", fill=(203, 213, 225))

        if geo_points:
            draw.text((54, 134), f"Mapped Coordinates: {len(geo_points)} point(s)", fill=(250, 204, 21))

        img.save(out_path)
        return out_path
    except Exception:
        pass

    tiny_png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )
    with open(out_path, "wb") as f:
        f.write(tiny_png)
    return out_path


def _generate_simulation_video_or_preview(prompt: str, geo_points: list[dict[str, Any]]) -> str:
    """توليد مقطع محاكاة MP4 عبر matplotlib أو عرض HTML5 خفيف."""
    os.makedirs(MEDIA_OUTPUT_DIR, exist_ok=True)
    mp4_path = os.path.join(MEDIA_OUTPUT_DIR, f"geolink_sim_{int(time.time())}.mp4")

    try:
        import matplotlib.pyplot as plt  # type: ignore
        from matplotlib.animation import FuncAnimation  # type: ignore

        fig, ax = plt.subplots(figsize=(6, 3.2))
        ax.set_xlim(0, 10)
        ax.set_ylim(0, 10)
        ax.set_title("GeoLink AI — Evolution & Spatial Simulation")
        (line,) = ax.plot([], [], lw=2.5)
        pts_count = max(5, len(geo_points) + 4)

        def _update(frame: int):
            xs = [i * (10.0 / pts_count) for i in range(frame + 1)]
            ys = [min(9.5, 1.5 + 0.7 * i + 0.4 * math.sin(i)) for i in range(frame + 1)]
            line.set_data(xs, ys)
            return (line,)

        anim = FuncAnimation(fig, _update, frames=pts_count, interval=180, blit=True)
        anim.save(mp4_path, writer="pillow", fps=5)
        plt.close(fig)
        if os.path.exists(mp4_path) and os.path.getsize(mp4_path) > 0:
            return mp4_path
    except Exception:
        pass

    html_path = os.path.join(MEDIA_OUTPUT_DIR, f"geolink_sim_{int(time.time())}.html")
    safe_title = html.escape(_clean_single_line(prompt)[:80] or "محاكاة GeoLink AI")
    html_content = (
        "<!doctype html><html dir='rtl' lang='ar'><head><meta charset='utf-8'>"
        "<style>body{font-family:sans-serif;background:#0f172a;color:#e2e8f0;padding:20px}"
        ".bar{height:10px;background:#38bdf8;border-radius:6px;animation:pulse 2s infinite}"
        "@keyframes pulse{0%{width:20%}50%{width:95%}100%{width:20%}}</style></head>"
        f"<body><h3>🎬 محاكاة GeoLink AI: {safe_title}</h3>"
        f"<p>عدد النقاط الجغرافية المرصودة: {len(geo_points)}</p>"
        "<div class='bar'></div></body></html>"
    )
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_content)
    return html_path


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
    disk_mem = _read_json_file(PLATFORM_MEMORY_PATH, {})
    return disk_mem if isinstance(disk_mem, dict) else {
        "metrics": {},
        "projects": [],
        "run_history": [],
        "skills_catalog": [],
    }


def build_rich_no_gemini_reply(
    prompt: str,
    internal_out: dict[str, Any],
    web_results: list[dict[str, str]] | None = None,
    geo_points: list[dict[str, Any]] | None = None,
    has_image: bool = False,
) -> str:
    """توليد رد عربي واضح ومهيكّل في وضع العمل بدون Gemini دون الاكتفاء بأرقام خام."""
    web_section = ""
    if web_results is not None:
        web_section = format_web_results_markdown(web_results) + "\n\n---\n\n"

    report = console.load_evolution_report() if isinstance(console.load_evolution_report(), dict) else {}
    mem_state = _load_memory_store_safely()
    cp = mem_state.get("checkpoint") if isinstance(mem_state.get("checkpoint"), dict) else {}

    shifts = int(report.get("total_shifts_completed", 0) or 0)
    drills = int(report.get("cumulative_drills", 0) or 0)
    obstacles = int(report.get("cumulative_obstacles_bypassed", 0) or 0)
    cycle_num = int(cp.get("last_completed_cycle", 0) or 0)

    action = internal_out.get("action")
    if action == "full_training_campaign":
        s = internal_out.get("summary", {}) if isinstance(internal_out.get("summary"), dict) else {}
        summary_line = (
            f"تم تنفيذ حملة تدريبية محلية بنجاح في الوضع المستقل (`{s.get('total_drills', 0)}` تمارين و`{s.get('gated_proposals_count', 0)}` مقترحات معتمدة)."
        )
    elif action == "evolution_report":
        summary_line = (
            f"النظام يعمل بثبات في الوضع المحلي/الاحتياطي مع `{shifts}` ورديات منجزة و`{drills}` تمريناً تراكمياً وتجاوز `{obstacles}` عوائق."
        )
    else:
        summary_line = (
            f"تم استلام توجيهك ومعالجته عبر المسار المحلي المستقل دون الحاجة لاتصال Gemini (`checkpoint #{cycle_num}`)."
        )

    notes: list[str] = [
        f"**الوضع التشغيلي:** وضع مستقل/احتياطي بدون Gemini؛ تم تسجيل المهمة (`{internal_out.get('task_id', 'cmd')}`) وتكليف `{internal_out.get('assigned_agent', 'agent_project_manager_agent')}`.",
        f"**مؤشرات التراكم الحالية:** {shifts} ورديات، {drills} تمريناً، و{obstacles} عوائق معالجة مع بقاء `app.py` محمياً.",
    ]
    if geo_points:
        notes.append(f"**المعطيات المكانية:** تم رصد `{len(geo_points)}` نقطة إحداثية وعرضها على الخريطة التفاعلية.")
    if has_image:
        notes.append("**المرفق البصري:** تم إرفاق الصورة في سجل الجلسة؛ فعّل وضع الشراكة مع Gemini ومفتاح API لقراءة تفاصيلها البصرية العميقة.")

    return web_section + (
        f"### 💡 {summary_line}\n"
        f"- {notes[0]}\n"
        f"- {notes[1]}\n"
        + (f"- {notes[2]}\n" if len(notes) > 2 else "")
        + (f"- {notes[3]}\n" if len(notes) > 3 else "")
        + "**الخطوة التالية:** يمكنك إطلاق أمر تطوير على `geolink_evolved_skills.py` أو التبديل إلى وضع الشراكة مع Gemini."
    )


def _check_app_syntax() -> tuple[bool, str]:
    """فحص سلامة صياغة app.py عبر ast.parse."""
    try:
        with open(__file__, "r", encoding="utf-8") as f:
            ast.parse(f.read())
        return True, "سليم (ast.parse ناجح)"
    except Exception as exc:
        return False, f"خطأ صياغة: {exc}"


# ==============================================================================
# الشريط الجانبي: الوضع المزدوج، الجلسات، والمزود
# ==============================================================================
with st.sidebar:
    st.subheader("🎛️ وضع التشغيل والجلسات")
    partner_mode = st.radio(
        "فصل وضع المحادثة والتشغيل",
        options=[
            "تلقائي (Gemini ثم المحلي)",
            "بشراكة Gemini",
            "بدون Gemini (محلي / احتياطي)",
        ],
        index=0,
    )

    st.caption(
        f"الحد المالي: `${console.config.budget_cap_usd}` | "
        f"حماية الواجهة: `مفعّلة (app.py محمي)`"
    )

    st.divider()
    st.markdown("### 🗂️ سجل المحادثات")
    if st.button("➕ محادثة جديدة", use_container_width=True):
        new_id = f"session_{int(time.time())}"
        new_sess = {
            "id": new_id,
            "title": f"محادثة #{len(st.session_state.sessions) + 1}",
            "created_utc": _utc_now(),
            "messages": [_default_welcome_message()],
        }
        st.session_state.sessions.append(new_sess)
        st.session_state.active_session_id = new_id
        _persist_sessions_to_disk(st.session_state.sessions, new_id)
        st.rerun()

    session_labels = [s["title"] for s in st.session_state.sessions]
    session_ids = [s["id"] for s in st.session_state.sessions]
    current_idx = session_ids.index(st.session_state.active_session_id) if st.session_state.active_session_id in session_ids else 0
    selected_title = st.selectbox("اختر جلسة محفوظة", session_labels, index=current_idx)
    chosen_id = session_ids[session_labels.index(selected_title)]
    if chosen_id != st.session_state.active_session_id:
        st.session_state.active_session_id = chosen_id
        _persist_sessions_to_disk(st.session_state.sessions, chosen_id)
        st.rerun()

    active_sess = _get_active_session()
    new_title_val = st.text_input("تسمية الجلسة الحالية", value=active_sess.get("title", ""))
    if st.button("✏️ حفظ الاسم", use_container_width=True) and _clean_single_line(new_title_val):
        active_sess["title"] = _clean_single_line(new_title_val)[:60]
        _persist_sessions_to_disk(st.session_state.sessions, active_sess["id"])
        st.rerun()

    dl_col1, dl_col2 = st.columns(2)
    with dl_col1:
        st.download_button(
            "⬇️ JSON",
            data=json.dumps(active_sess, ensure_ascii=False, indent=2),
            file_name=f"{active_sess['id']}.json",
            mime="application/json",
            use_container_width=True,
        )
    with dl_col2:
        st.download_button(
            "⬇️ MD",
            data=_session_to_markdown(active_sess),
            file_name=f"{active_sess['id']}.md",
            mime="text/markdown",
            use_container_width=True,
        )

    if st.button("🧹 مسح رسائل الجلسة", use_container_width=True):
        active_sess["messages"] = [_default_welcome_message()]
        _persist_sessions_to_disk(st.session_state.sessions, active_sess["id"])
        st.rerun()

    st.divider()
    st.markdown("### ⚙️ إعدادات بوابة النماذج")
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

clean_key = _clean_single_line(api_key_input)
clean_base = _clean_base_url(base_url_input, default_url)
clean_model = _clean_single_line(model_input) or default_model

if partner_mode == "بدون Gemini (محلي / احتياطي)":
    effective_use_gemini = False
    mode_badge = "🟢 الوضع النشط: **بدون Gemini (محلي / احتياطي)** — تشغيل مستقل وحفظ فوري."
elif partner_mode == "بشراكة Gemini":
    effective_use_gemini = bool(clean_key)
    mode_badge = (
        f"✨ الوضع النشط: **بشراكة Gemini ({clean_model})**."
        if effective_use_gemini
        else "⚠️ اخترت **بشراكة Gemini** ولكن لم يُدخل مفتاح API بعد؛ أضف المفتاح أو بدّل إلى الوضع المحلي."
    )
else:
    effective_use_gemini = bool(clean_key)
    mode_badge = (
        f"🤖 الوضع التلقائي: **شراكة Gemini ({clean_model})** مع سقوط آمن للمسار المحلي."
        if effective_use_gemini
        else "🔄 الوضع التلقائي: **المسار المحلي المستقل** (لا يوجد مفتاح API حالياً)."
    )

st.title("🤖 GeoLink AI — غرفة القيادة وتطوير البنية")
st.markdown(f"<div class='geolink-status-bar'>{mode_badge}</div>", unsafe_allow_html=True)

tab_chat, tab_nightly, tab_teams, tab_memory, tab_reports, tab_obstacles, tab_learning = st.tabs(
    [
        "💬 المحادثة وتطوير البنية",
        "🌙 المهام الليلية والمزامنة",
        "🧩 فرق العمل والمنسّق",
        "📦 المشاريع والذاكرة",
        "📊 التقارير والتطوير",
        "🛡️ العوائق",
        "🧠 المهارات والتعلّم",
    ]
)

# ==============================================================================
# التبويب 1: المحادثة + تطوير البنية مباشرة + الوسائط والخرائط
# ==============================================================================
with tab_chat:
    active_sess = _get_active_session()

    st.markdown("**أوامر سريعة لتطوير البنية والمحادثة:**")
    d1, d2, d3, d4 = st.columns(4)
    if d1.button("🛠️ أضف مهارة محادثة منظمة", use_container_width=True):
        st.session_state.pending_quick_prompt = (
            "طوّر مهارة craft_conversational_response في geolink_evolved_skills.py "
            "لصياغة ردود عربية واضحة وعملية دون حشو أو أرقام خام حتى عند توقف Gemini وادفعها إلى GitHub"
        )
        st.rerun()
    if d2.button("🧹 نقّ وقلّص ملف المهارات", use_container_width=True):
        st.session_state.pending_quick_prompt = (
            "طوّر وقلّص ملف geolink_evolved_skills.py بإزالة التكرار وتوحيد SKILL_REGISTRY وحماية الدوال وادفعه إلى GitHub"
        )
        st.rerun()
    if d3.button("🗺️ خريطة نقاط مراقبة", use_container_width=True):
        st.session_state.pending_quick_prompt = (
            "ولّد خريطة نقاط مراقبة: قمة المنحدر 15.3694, 44.1910 | وادي الرصد 15.3520, 44.2050"
        )
        st.rerun()
    if d4.button("🎬 محاكاة ومخطط بصري", use_container_width=True):
        st.session_state.pending_quick_prompt = (
            "ولّد صورة مخطط توضيحي وفيديو محاكاة لتطور البنية والمؤشرات"
        )
        st.rerun()

    cfg_col1, cfg_col2 = st.columns(2)
    with cfg_col1:
        forced_target_file = st.selectbox(
            "ملف التطوير المستهدف عند إرسال أمر تطوير",
            options=[
                "تلقائي من الرسالة",
                "geolink_evolved_skills.py",
                "geolink_orchestrator.py",
                "memory_store.py",
                "model_gateway.py",
            ],
            index=1,
        )
    with cfg_col2:
        history_search = st.text_input(
            "بحث سريع في رسائل الجلسة الحالية",
            placeholder="اكتب كلمة للبحث في سجل هذه الجلسة...",
        )

    with st.expander("📎 إرفاق صورة أو إحداثيات / خريطة مع الرسالة القادمة", expanded=False):
        att_col1, att_col2 = st.columns(2)
        with att_col1:
            uploaded_img = st.file_uploader(
                "ارفع صورة (PNG, JPG, WEBP)",
                type=["png", "jpg", "jpeg", "webp"],
                key="chat_img_uploader",
            )
        with att_col2:
            geo_input_text = st.text_area(
                "إحداثيات أو GeoJSON (كل سطر: الاسم lat, lon)",
                height=95,
                placeholder="مثال:\nنقطة الرصد 1: 15.3694, 44.1910\nنقطة الرصد 2: 15.3580, 44.1985",
                key="chat_geo_input",
            )

    search_q = _clean_single_line(history_search).lower()
    for msg in active_sess["messages"]:
        msg_text = str(msg.get("content", ""))
        if search_q and search_q not in msg_text.lower() and msg.get("role") != "system":
            continue
        with st.chat_message(msg.get("role", "assistant")):
            if msg.get("mode_label"):
                st.caption(f"الوضع: {msg['mode_label']}")
            st.markdown(msg_text)

            img_p = msg.get("image_path") or ""
            if img_p and os.path.exists(img_p):
                st.image(img_p, use_container_width=True)
                with open(img_p, "rb") as f_img:
                    st.download_button(
                        "⬇️ تحميل الصورة",
                        data=f_img.read(),
                        file_name=os.path.basename(img_p),
                        mime="image/png",
                        key=f"dl_img_{hash(img_p + str(msg.get('timestamp_utc', '')))}_{msg.get('role')}",
                    )

            vid_p = msg.get("video_path") or ""
            if vid_p and os.path.exists(vid_p):
                if vid_p.endswith(".mp4"):
                    st.video(vid_p)
                elif vid_p.endswith(".html"):
                    with open(vid_p, "r", encoding="utf-8") as f_h:
                        st.components.v1.html(f_h.read(), height=170)

            pts = msg.get("geo_points") or []
            if isinstance(pts, list) and pts:
                _render_geo_map(pts)

    default_chat_val = st.session_state.pending_quick_prompt
    if default_chat_val:
        st.session_state.pending_quick_prompt = ""

    prompt = st.chat_input("اكتب أمر تطوير البنية أو سؤالك أو اطلب صورة/فيديو/خريطة...")
    if not prompt and default_chat_val:
        prompt = default_chat_val

    if prompt:
        clean_prompt = prompt.strip()
        parsed_geo = _parse_geo_points(geo_input_text)
        if not parsed_geo:
            parsed_geo = _parse_geo_points(clean_prompt)

        saved_uploaded_img_path = ""
        if uploaded_img is not None:
            os.makedirs(MEDIA_OUTPUT_DIR, exist_ok=True)
            ext = os.path.splitext(uploaded_img.name)[1].lower() or ".png"
            saved_uploaded_img_path = os.path.join(
                MEDIA_OUTPUT_DIR, f"upload_{int(time.time())}{ext}"
            )
            with open(saved_uploaded_img_path, "wb") as uf:
                uf.write(uploaded_img.getvalue())

        user_msg_obj = {
            "role": "user",
            "timestamp_utc": _utc_now(),
            "mode_label": "القائد",
            "content": clean_prompt,
            "image_path": saved_uploaded_img_path,
            "geo_points": parsed_geo,
        }
        active_sess["messages"].append(user_msg_obj)
        if len(active_sess["messages"]) == 2:
            active_sess["title"] = clean_prompt[:38] or active_sess["title"]

        with st.chat_message("user"):
            st.markdown(clean_prompt)
            if saved_uploaded_img_path and os.path.exists(saved_uploaded_img_path):
                st.image(saved_uploaded_img_path, caption="صورة مرفقة", width=360)
            if parsed_geo:
                _render_geo_map(parsed_geo)

        with st.chat_message("assistant"):
            status_box = st.status("جاري معالجة الأمر وتحديث البنية...", expanded=False)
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

            want_img, want_vid, want_map = _wants_media_generation(clean_prompt)
            generated_img_path = ""
            generated_vid_path = ""

            if want_img:
                status_box.write("🖼️ جاري توليد المخطط/الصورة...")
                generated_img_path = _generate_diagram_png(clean_prompt, parsed_geo)

            if want_vid:
                status_box.write("🎬 جاري توليد محاكاة الفيديو...")
                generated_vid_path = _generate_simulation_video_or_preview(clean_prompt, parsed_geo)

            if want_map and not parsed_geo:
                parsed_geo = [
                    {"name": "موقع الرصد الرئيسي", "lat": 15.3694, "lon": 44.1910, "risk": "متابعة"},
                    {"name": "قطاع الاستشعار الثانوي", "lat": 15.3580, "lon": 44.1985, "risk": "منخفض"},
                ]

            target_evo_file = should_evolve_file(clean_prompt, forced_target=forced_target_file)
            used_mode_label = "بدون Gemini (محلي / احتياطي)"

            if effective_use_gemini and clean_key:
                used_mode_label = f"بشراكة Gemini ({clean_model})"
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
                        f"[قيد صارم: نفّذ التطوير على الملف {target_evo_file} فقط، ويُمنع منعاً باتاً تعديل app.py أو أي ملف واجهة]."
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
                    report = console.load_evolution_report() if isinstance(console.load_evolution_report(), dict) else {}
                    web_context_str = (
                        "\nنتائج البحث من الويب:\n"
                        + json.dumps(web_results, ensure_ascii=False)
                        if web_results
                        else ""
                    )
                    geo_context_str = (
                        "\nالإحداثيات الجغرافية المرفقة:\n"
                        + json.dumps(parsed_geo, ensure_ascii=False)
                        if parsed_geo
                        else ""
                    )
                    img_note = (
                        f"\nتم إرفاق صورة من المستخدم ({os.path.basename(saved_uploaded_img_path)})."
                        if saved_uploaded_img_path
                        else ""
                    )
                    sys_prompt = (
                        "أنت الوكيل القائد لمنظومة GeoLink AI وتساعد القائد في تطوير بنية النموذج والمهارات. "
                        f"إحصاءات التطور: ورديات={report.get('total_shifts_completed', 0)}، "
                        f"تمارين={report.get('cumulative_drills', 0)}، عوائق متجاوزة={report.get('cumulative_obstacles_bypassed', 0)}. "
                        f"نتيجة التنفيذ الداخلي: {json.dumps(internal_out, ensure_ascii=False)}."
                        f"{web_context_str}{geo_context_str}{img_note}\n"
                        "أجب بالعربية بوضوح وعمق دون حشو: ابدأ بخلاصة مباشرة، ثم نقاط عملية مركّزة، ثم خطوة تطوير واضحة."
                    )
                    gw_res = gateway.generate(
                        prompt=clean_prompt,
                        system_prompt=sys_prompt,
                        history=active_sess["messages"][:-1],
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
                        used_mode_label = "احتياطي محلي (تعذّر اتصال Gemini)"
                        reply = (
                            f"⚠️ تعذّر الاتصال عبر بوابة النماذج (`{gw_res.get('error', '')}`)؛ تم التبديل للمسار المحلي.\n\n"
                            + build_rich_no_gemini_reply(
                                clean_prompt,
                                internal_out,
                                web_results=web_results,
                                geo_points=parsed_geo,
                                has_image=bool(saved_uploaded_img_path),
                            )
                        )
            else:
                reply = build_rich_no_gemini_reply(
                    clean_prompt,
                    internal_out,
                    web_results=web_results,
                    geo_points=parsed_geo,
                    has_image=bool(saved_uploaded_img_path),
                )

            if generated_img_path:
                reply += f"\n\n🖼️ **تم توليد المخطط البصري وحفظه في:** `{generated_img_path}`"
            if generated_vid_path:
                reply += f"\n\n🎬 **تم توليد ملف المحاكاة وحفظه في:** `{generated_vid_path}`"

            status_box.update(label="اكتمل التنفيذ", state="complete", expanded=False)
            st.caption(f"الوضع: {used_mode_label}")
            st.markdown(reply)

            if generated_img_path and os.path.exists(generated_img_path):
                st.image(generated_img_path, use_container_width=True)
            if generated_vid_path and os.path.exists(generated_vid_path):
                if generated_vid_path.endswith(".mp4"):
                    st.video(generated_vid_path)
                else:
                    with open(generated_vid_path, "r", encoding="utf-8") as f_sim:
                        st.components.v1.html(f_sim.read(), height=170)
            if parsed_geo:
                _render_geo_map(parsed_geo)

            assistant_msg_obj = {
                "role": "assistant",
                "timestamp_utc": _utc_now(),
                "mode_label": used_mode_label,
                "content": reply,
                "image_path": generated_img_path,
                "video_path": generated_vid_path,
                "geo_points": parsed_geo if (want_map or parsed_geo) else [],
            }
            active_sess["messages"].append(assistant_msg_obj)
            _persist_sessions_to_disk(st.session_state.sessions, active_sess["id"])
            _sync_checkpoint_to_memory(used_mode_label, clean_prompt)

# ==============================================================================
# التبويب 2: المهام الليلية والمزامنة وحفظ الـ Checkpoint
# ==============================================================================
with tab_nightly:
    st.subheader("🌙 المهام الليلية المستمرة ونقاط التوقف (Checkpoint)")
    st.caption("إدارة وضع التشغيل الليلي وحفظ الحالة في state/platform_memory.json دون المساس بـ app.py.")

    mem_now = _load_memory_store_safely()
    cp_now = mem_now.get("checkpoint") if isinstance(mem_now.get("checkpoint"), dict) else {}
    syntax_ok, syntax_msg = _check_app_syntax()

    n1, n2, n3, n4 = st.columns(4)
    n1.metric("رقم نقطة التوقف", cp_now.get("last_completed_cycle", 0))
    n2.metric("حالة الليل", "مفعّل" if st.session_state.nightly_enabled else "متوقف")
    n3.metric("حماية app.py", "محمي بالكامل")
    n4.metric("صياغة app.py", "سليمة" if syntax_ok else "تحذير")

    toggle_nightly = st.toggle(
        "تفعيل وضع المهام الليلية المستمرة في الواجهة والذاكرة",
        value=st.session_state.nightly_enabled,
    )
    if toggle_nightly != st.session_state.nightly_enabled:
        st.session_state.nightly_enabled = toggle_nightly
        _sync_checkpoint_to_memory(
            mode_used="وضع ليلي" if toggle_nightly else "وضع اعتيادي",
            last_topic=str(cp_now.get("last_topic") or "تحديث حالة المهام الليلية"),
            nightly_active=toggle_nightly,
        )
        st.rerun()

    col_a, col_b = st.columns(2)
    with col_a:
        if st.button("💾 حفظ Checkpoint الآن", use_container_width=True):
            updated_cp = _sync_checkpoint_to_memory(
                mode_used="بدون Gemini (محلي)" if not effective_use_gemini else f"Gemini ({clean_model})",
                last_topic="حفظ يدوي من لوحة المهام الليلية",
                nightly_active=st.session_state.nightly_enabled,
            )
            st.success(f"تم حفظ نقطة التوقف #{updated_cp.get('last_completed_cycle')} في state/platform_memory.json.")
            st.rerun()

    with col_b:
        if st.button("⚡ تشغيل دورة تدريبية محلية سريعة", use_container_width=True):
            try:
                camp_out = console.execute_command("تشغيل حملة تدريبية وتطويرية")
            except Exception as exc:
                camp_out = {"action": "fallback", "error": str(exc)}
            _sync_checkpoint_to_memory(
                mode_used="تشغيل ليلي/محلي",
                last_topic="دورة تدريبية محلية من تبويب المهام الليلية",
                nightly_active=st.session_state.nightly_enabled,
            )
            st.info(f"تم تنفيذ الدورة: `{camp_out.get('action', 'completed')}`.")
            st.rerun()

    st.markdown("### 📌 تفاصيل نقطة التوقف والجدولة السحابية")
    st.markdown(f"- **آخر موضوع مسجّل:** `{cp_now.get('last_topic', '—')}`")
    st.markdown(f"- **آخر تحديث (UTC):** `{cp_now.get('updated_utc', '—')}`")
    st.markdown(f"- **وضع الشراكة الأخير:** `{cp_now.get('partner_mode', '—')}`")
    st.markdown(f"- **فحص صياغة الواجهة:** `{syntax_msg}`")

    with st.expander("☁️ ملف GitHub Actions الجاهز للمهام الليلية السحابية"):
        wf_yaml = _build_nightly_workflow_yaml()
        st.code(wf_yaml, language="yaml")
        st.download_button(
            "⬇️ تحميل geolink_nightly.yml",
            data=wf_yaml,
            file_name="geolink_nightly.yml",
            mime="text/yaml",
            use_container_width=True,
        )

# ==============================================================================
# التبويبات 3 إلى 7: فرق العمل، الذاكرة، التقارير، العوائق، والتعلّم
# ==============================================================================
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
    report = console.load_evolution_report() if isinstance(console.load_evolution_report(), dict) else {}
    if not report:
        st.info("لا يوجد تقرير محفوظ في `state/night_evolution_report.json` حتى الآن.")
    else:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("الورديات", report.get("total_shifts_completed", 0))
        c2.metric("التمارين", report.get("cumulative_drills", 0))
        c3.metric("المراحل", report.get("cumulative_phases_completed", 0))
        c4.metric("العوائق المتجاوزة", report.get("cumulative_obstacles_bypassed", 0))

        roadmap = report.get("roadmap_progress", {})
        if isinstance(roadmap, dict) and roadmap:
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
    report = console.load_evolution_report() if isinstance(console.load_evolution_report(), dict) else {}
    obstacles = report.get("recent_obstacles", []) if isinstance(report.get("recent_obstacles"), list) else []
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
