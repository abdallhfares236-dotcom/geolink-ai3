from __future__ import annotations

import ast
import base64
from datetime import datetime, timezone
import json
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
    page_title="GeoLink AI",
    page_icon="✦",
    layout="centered",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .main .block-container {
        direction: rtl;
        text-align: right;
        max-width: 820px;
        padding-top: 1.5rem;
        padding-bottom: 5rem;
    }
    .stChatMessage {
        direction: rtl;
        text-align: right;
        border-radius: 16px;
        padding: 0.4rem 0.6rem;
    }
    [data-testid="stSidebar"] {
        direction: rtl;
        text-align: right;
    }
    .gemini-header {
        text-align: center;
        margin-bottom: 1.2rem;
    }
    .gemini-header h1 {
        font-size: 1.75rem;
        font-weight: 600;
        margin-bottom: 0.25rem;
    }
    .gemini-pill {
        display: inline-block;
        font-size: 0.8rem;
        padding: 3px 10px;
        border-radius: 999px;
        border: 1px solid rgba(128, 128, 128, 0.25);
        background: rgba(128, 128, 128, 0.07);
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
    if not val:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(val))
    return re.sub(r"\s+", " ", cleaned).strip().strip("'\"")


def _clean_base_url(val: str | None, fallback: str) -> str:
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
            "أهلاً بك. يمكنك الكتابة أو إرفاق الصور والخرائط مباشرة من شريط الإدخال بالأسفل، "
            "وطلب توليد الصور أو تطوير المهارات. جميع الأوضاع والإعدادات والسجلات متاحة في القائمة الجانبية."
        ),
        "images": [],
        "geo_points": [],
    }


def _load_sessions_from_disk() -> list[dict[str, Any]]:
    raw = _read_json_file(CHAT_HISTORY_PATH, None)
    if isinstance(raw, dict) and isinstance(raw.get("sessions"), list) and raw["sessions"]:
        cleaned: list[dict[str, Any]] = []
        for idx, sess in enumerate(raw["sessions"]):
            if not isinstance(sess, dict):
                continue
            msgs = sess.get("messages")
            if not isinstance(msgs, list) or not msgs:
                msgs = [_default_welcome_message()]
            cleaned.append(
                {
                    "id": str(sess.get("id") or f"session_{idx + 1}"),
                    "title": str(sess.get("title") or f"محادثة #{idx + 1}"),
                    "created_utc": str(sess.get("created_utc") or _utc_now()),
                    "messages": msgs,
                }
            )
        if cleaned:
            return cleaned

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
            "title": "محادثة جديدة",
            "created_utc": _utc_now(),
            "messages": [_default_welcome_message()],
        }
    ]


def _persist_sessions_to_disk(sessions: list[dict[str, Any]], active_id: str) -> None:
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
                    "images": [str(p) for p in (m.get("images") or []) if p],
                    "geo_points": m.get("geo_points") if isinstance(m.get("geo_points"), list) else [],
                }
            )
        trimmed.append(
            {
                "id": str(sess.get("id") or "session_1"),
                "title": str(sess.get("title") or "محادثة")[:70],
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
        "last_topic": _clean_single_line(last_topic)[:140] or "محادثة",
        "nightly_loop_enabled": current_nightly,
        "protected_ui_untouched": True,
        "sync_github": True,
    }
    mem["checkpoint"] = cp
    mem["last_ui_sync_utc"] = _utc_now()
    _write_json_file(PLATFORM_MEMORY_PATH, mem)
    return cp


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
    if not web_results:
        return "🌐 **البحث في الويب:** تعذّر الوصول للنتائج حالياً."

    lines = ["🌐 **نتائج البحث:**"]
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


def _wants_image_generation(prompt: str) -> bool:
    low = (prompt or "").lower()
    triggers = (
        "ولّد صورة",
        "ولد صورة",
        "اصنع صورة",
        "ارسم",
        "صورة لـ",
        "صورة عن",
        "مخطط",
        "generate image",
        "draw ",
    )
    return any(t in low for t in triggers)


def _generate_image_via_gemini(
    prompt: str,
    api_key: str,
    base_url: str,
    out_path: str,
) -> bool:
    """محاولة توليد صورة عبر Gemini API وحفظها في out_path."""
    key = _clean_single_line(api_key)
    if not key:
        return False

    root = _clean_base_url(base_url, "https://generativelanguage.googleapis.com")
    root = re.sub(r"/(?:v1beta|v1|openai)/?$", "", root)

    try:
        imagen_url = (
            f"{root}/v1beta/models/imagen-3.0-generate-002:predict"
            f"?key={urllib.parse.quote(key)}"
        )
        payload = json.dumps(
            {
                "instances": [{"prompt": _clean_single_line(prompt)}],
                "parameters": {"sampleCount": 1},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            imagen_url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        preds = data.get("predictions") or []
        if preds and isinstance(preds[0], dict):
            b64 = preds[0].get("bytesBase64Encoded") or preds[0].get("b64_json")
            if b64:
                with open(out_path, "wb") as f:
                    f.write(base64.b64decode(b64))
                return os.path.exists(out_path) and os.path.getsize(out_path) > 0
    except Exception:
        pass

    try:
        gen_url = (
            f"{root}/v1beta/models/gemini-2.0-flash-preview-image-generation:generateContent"
            f"?key={urllib.parse.quote(key)}"
        )
        payload = json.dumps(
            {
                "contents": [{"parts": [{"text": _clean_single_line(prompt)}]}],
                "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            gen_url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for cand in data.get("candidates") or []:
            parts = ((cand or {}).get("content") or {}).get("parts") or []
            for part in parts:
                inline = (part or {}).get("inlineData") or (part or {}).get("inline_data") or {}
                b64 = inline.get("data")
                if b64:
                    with open(out_path, "wb") as f:
                        f.write(base64.b64decode(b64))
                    return os.path.exists(out_path) and os.path.getsize(out_path) > 0
    except Exception:
        pass

    return False


def _generate_image_for_chat(
    prompt: str,
    geo_points: list[dict[str, Any]],
    api_key: str = "",
    base_url: str = "https://generativelanguage.googleapis.com",
    allow_gemini: bool = False,
) -> tuple[str, str]:
    """توليد صورة عبر Gemini إن أمكن، وإلا رسم مخطط محلي؛ يرجع (المسار، مصدر التوليد)."""
    os.makedirs(MEDIA_OUTPUT_DIR, exist_ok=True)
    out_path = os.path.join(MEDIA_OUTPUT_DIR, f"img_{int(time.time() * 1000)}.png")

    if allow_gemini and _clean_single_line(api_key):
        if _generate_image_via_gemini(prompt, api_key, base_url, out_path):
            return out_path, "Gemini"

    try:
        from PIL import Image, ImageDraw  # type: ignore

        img = Image.new("RGB", (920, 460), color=(19, 26, 40))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle(
            [20, 20, 900, 440],
            radius=22,
            outline=(110, 168, 254),
            width=3,
            fill=(26, 36, 56),
        )
        draw.text((48, 48), "GeoLink AI", fill=(186, 230, 253))
        draw.text((48, 86), _clean_single_line(prompt)[:95], fill=(226, 232, 240))
        if geo_points:
            draw.text(
                (48, 122),
                f"Coordinates: {len(geo_points)} point(s)",
                fill=(134, 239, 172),
            )
        for idx in range(7):
            x0 = 56 + idx * 116
            h = 55 + ((idx * 31) % 130)
            draw.rounded_rectangle(
                [x0, 382 - h, x0 + 74, 382],
                radius=10,
                fill=(96, 165, 250) if idx % 2 == 0 else (52, 211, 153),
            )
        img.save(out_path)
        return out_path, "محلي"
    except Exception:
        pass

    tiny_png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )
    with open(out_path, "wb") as f:
        f.write(tiny_png)
    return out_path, "محلي"


def _parse_geo_from_bytes_or_text(raw_text: str) -> list[dict[str, Any]]:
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
                coords = (feat.get("geometry") or {}).get("coordinates") or []
                if isinstance(coords, (list, tuple)) and len(coords) >= 2:
                    lon, lat = float(coords[0]), float(coords[1])
                    if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                        props = feat.get("properties") or {}
                        points.append(
                            {
                                "name": str(props.get("name") or f"نقطة {idx}"),
                                "lat": lat,
                                "lon": lon,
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
                a, b = float(nums[0]), float(nums[1])
                if -90.0 <= a <= 90.0 and -180.0 <= b <= 180.0:
                    points.append({"name": f"موقع {idx}", "lat": a, "lon": b})
            except ValueError:
                continue
    return points


def _latest_team_summary(reports: list[dict[str, Any]], team_name: str) -> tuple[str, str]:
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
        "### حالة فرق العمل\n"
        f"- **التخطيط:** {pln_status} — {pln_note}\n"
        f"- **الباحث:** {res_status} — {res_note}\n"
        f"- **المبرمج:** {cod_status} — {cod_note}\n"
        f"- **المختبر:** {tst_status} — {tst_note}\n"
        f"- **المراجعة الأمنية:** {sec_status} — {sec_note}"
    )

    gh = orch_res.get("github", {}) if isinstance(orch_res.get("github"), dict) else {}
    committed = bool(gh.get("committed", False))
    commit_sha = gh.get("commit_sha") or gh.get("sha") or "-"

    if not orch_res.get("ok"):
        return web_section + (
            f"لم تكتمل دورة التطوير والرفع: {cod_note if cod_status.startswith('❌') else tst_note}\n\n"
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
        f"اكتملت دورة التطوير والاختبار والمراجعة الأمنية على `{target_file}`.\n\n"
        f"- **الدوال:** {funcs_str}\n"
        f"- **الاختبار:** {tst_note}\n"
        f"- **GitHub:** {'تم الدفع' if committed else 'لم يتم الدفع'} (`{commit_sha}`)\n"
        f"- **المدة:** `{orch_res.get('duration_ms', 0)}` ms\n\n"
        f"{teams_block}"
    )


def _load_memory_store_safely() -> dict[str, Any]:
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


def build_no_gemini_reply(
    prompt: str,
    internal_out: dict[str, Any],
    web_results: list[dict[str, str]] | None = None,
    geo_points: list[dict[str, Any]] | None = None,
    has_image: bool = False,
) -> str:
    web_section = ""
    if web_results is not None:
        web_section = format_web_results_markdown(web_results) + "\n\n---\n\n"

    report = console.load_evolution_report() if isinstance(console.load_evolution_report(), dict) else {}
    shifts = int(report.get("total_shifts_completed", 0) or 0)
    drills = int(report.get("cumulative_drills", 0) or 0)
    obstacles = int(report.get("cumulative_obstacles_bypassed", 0) or 0)

    action = internal_out.get("action")
    if action == "full_training_campaign":
        s = internal_out.get("summary", {}) if isinstance(internal_out.get("summary"), dict) else {}
        lead = (
            f"تم تنفيذ دورة التدريب في الوضع المحلي/الاحتياطي دون Gemini (`{s.get('total_drills', 0)}` تمارين و`{s.get('gated_proposals_count', 0)}` مقترحات معتمدة)."
        )
    elif action == "evolution_report":
        lead = (
            f"النظام يعمل عبر المسار المحلي دون Gemini: `{shifts}` ورديات منجزة و`{drills}` تمريناً و`{obstacles}` عوائق معالجة."
        )
    else:
        lead = (
            f"تمت معالجة طلبك في الوضع المحلي/الاحتياطي بدون Gemini وتكليف `{internal_out.get('assigned_agent', 'agent_project_manager_agent')}`."
        )

    bullets = [
        f"**الوضع:** بدون Gemini (محلي / احتياطي) — معرّف المهمة `{internal_out.get('task_id', 'cmd')}`.",
        f"**السجل التراكمي:** {shifts} ورديات، {drills} تمريناً، و{obstacles} عوائق متجاوزة.",
    ]
    if geo_points:
        bullets.append(f"**الإحداثيات:** تم تحديد {len(geo_points)} موقع جغرافي وعرضه على الخريطة.")
    if has_image:
        bullets.append("**الصورة المرفقة:** حُفظت الصورة في الجلسة؛ فعّل وضع الشراكة مع Gemini ومفتاح API للتحليل البصري العميق.")

    return web_section + (
        f"{lead}\n\n"
        + "\n".join(f"- {b}" for b in bullets)
        + "\n\nيمكنك المتابعة هنا أو التبديل إلى **بشراكة Gemini** من القائمة الجانبية."
    )


def _check_app_syntax() -> tuple[bool, str]:
    try:
        with open(__file__, "r", encoding="utf-8") as f:
            ast.parse(f.read())
        return True, "سليم"
    except Exception as exc:
        return False, str(exc)


# ==============================================================================
# القائمة الجانبية: كافة الأوضاع، الجلسات، المزود، المهام الليلية، والسجلات
# ==============================================================================
with st.sidebar:
    st.markdown("## ☰ أوضاع GeoLink AI")

    partner_mode = st.radio(
        "وضع المحادثة والتشغيل",
        options=[
            "تلقائي",
            "بشراكة Gemini",
            "بدون Gemini",
        ],
        index=0,
    )

    st.divider()
    st.markdown("### المحادثات")
    if st.button("＋ محادثة جديدة", use_container_width=True):
        new_id = f"session_{int(time.time() * 1000)}"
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
    cur_idx = session_ids.index(st.session_state.active_session_id) if st.session_state.active_session_id in session_ids else 0
    picked_title = st.selectbox("الجلسات المحفوظة", session_labels, index=cur_idx)
    picked_id = session_ids[session_labels.index(picked_title)]
    if picked_id != st.session_state.active_session_id:
        st.session_state.active_session_id = picked_id
        _persist_sessions_to_disk(st.session_state.sessions, picked_id)
        st.rerun()

    active_sess = _get_active_session()
    st.download_button(
        "تنزيل المحادثة (JSON)",
        data=json.dumps(active_sess, ensure_ascii=False, indent=2),
        file_name=f"{active_sess['id']}.json",
        mime="application/json",
        use_container_width=True,
    )
    if st.button("مسح رسائل الجلسة", use_container_width=True):
        active_sess["messages"] = [_default_welcome_message()]
        _persist_sessions_to_disk(st.session_state.sessions, active_sess["id"])
        st.rerun()

    st.divider()
    st.markdown("### المزود والنموذج")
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
    st.markdown("### المهام الليلية والذاكرة")
    mem_now = _load_memory_store_safely()
    cp_now = mem_now.get("checkpoint") if isinstance(mem_now.get("checkpoint"), dict) else {}

    nightly_toggle = st.toggle(
        "وضع المهام الليلية",
        value=st.session_state.nightly_enabled,
    )
    if nightly_toggle != st.session_state.nightly_enabled:
        st.session_state.nightly_enabled = nightly_toggle
        _sync_checkpoint_to_memory(
            mode_used="ليلي" if nightly_toggle else partner_mode,
            last_topic=str(cp_now.get("last_topic") or "تبديل وضع المهام الليلية"),
            nightly_active=nightly_toggle,
        )
        st.rerun()

    if st.button("حفظ Checkpoint", use_container_width=True):
        cp_saved = _sync_checkpoint_to_memory(
            mode_used=partner_mode,
            last_topic="حفظ نقطة توقف من القائمة الجانبية",
            nightly_active=st.session_state.nightly_enabled,
        )
        st.caption(f"تم حفظ Checkpoint #{cp_saved.get('last_completed_cycle', 1)}")

    syntax_ok, syntax_msg = _check_app_syntax()
    st.caption(
        f"Checkpoint: #{cp_now.get('last_completed_cycle', 0)} | "
        f"app.py محمي ({syntax_msg})"
    )

    with st.expander("حالة النظام والفرق"):
        st.json(
            {
                "last_checkpoint": cp_now,
                "last_orchestration_ok": bool(
                    st.session_state.last_orchestration
                    and st.session_state.last_orchestration.get("ok")
                ),
            }
        )

clean_key = _clean_single_line(api_key_input)
clean_base = _clean_base_url(base_url_input, default_url)
clean_model = _clean_single_line(model_input) or default_model

if partner_mode == "بدون Gemini":
    effective_use_gemini = False
    mode_label = "بدون Gemini"
elif partner_mode == "بشراكة Gemini":
    effective_use_gemini = bool(clean_key)
    mode_label = f"بشراكة Gemini ({clean_model})" if effective_use_gemini else "بشراكة Gemini (بانتظار المفتاح)"
else:
    effective_use_gemini = bool(clean_key)
    mode_label = f"تلقائي · Gemini ({clean_model})" if effective_use_gemini else "تلقائي · بدون Gemini"

# ==============================================================================
# واجهة المحادثة الرئيسية (شبيهة بجمناي)
# ==============================================================================
st.markdown(
    f"<div class='gemini-header'><h1>GeoLink AI</h1><span class='gemini-pill'>{mode_label}</span></div>",
    unsafe_allow_html=True,
)

active_sess = _get_active_session()

for msg in active_sess["messages"]:
    with st.chat_message(msg.get("role", "assistant")):
        st.markdown(msg.get("content", ""))
        for img_p in msg.get("images") or []:
            if img_p and os.path.exists(img_p):
                st.image(img_p, use_container_width=True)
                with open(img_p, "rb") as f_img:
                    st.download_button(
                        "تنزيل الصورة",
                        data=f_img.read(),
                        file_name=os.path.basename(img_p),
                        mime="image/png",
                        key=f"dl_{hash(img_p + str(msg.get('timestamp_utc', '')))}_{msg.get('role')}",
                    )
        pts = msg.get("geo_points") or []
        if isinstance(pts, list) and pts:
            st.map([{"lat": p["lat"], "lon": p["lon"]} for p in pts], zoom=10)

submission = st.chat_input(
    "اسأل GeoLink AI أو أرفق صورة/إحداثيات أو اطلب توليد صورة...",
    accept_file="multiple",
    file_type=["png", "jpg", "jpeg", "webp", "geojson", "json", "csv", "txt"],
)

if submission:
    raw_text = ""
    attached_files: list[Any] = []

    if hasattr(submission, "text") or hasattr(submission, "files"):
        raw_text = (getattr(submission, "text", "") or "").strip()
        attached_files = list(getattr(submission, "files", []) or [])
    else:
        raw_text = str(submission).strip()

    saved_imgs: list[str] = []
    parsed_geo: list[dict[str, Any]] = []
    os.makedirs(MEDIA_OUTPUT_DIR, exist_ok=True)

    for idx, f_obj in enumerate(attached_files):
        fname = getattr(f_obj, "name", f"file_{idx}")
        data_bytes = f_obj.getvalue()
        low_name = fname.lower()
        if low_name.endswith((".png", ".jpg", ".jpeg", ".webp")):
            ext = os.path.splitext(low_name)[1] or ".png"
            out_img = os.path.join(MEDIA_OUTPUT_DIR, f"in_{int(time.time() * 1000)}_{idx}{ext}")
            with open(out_img, "wb") as out_f:
                out_f.write(data_bytes)
            saved_imgs.append(out_img)
        else:
            decoded = data_bytes.decode("utf-8", errors="ignore")
            parsed_geo.extend(_parse_geo_from_bytes_or_text(decoded))

    if not parsed_geo and raw_text:
        parsed_geo = _parse_geo_from_bytes_or_text(raw_text)

    user_display_text = raw_text or ("صورة مرفقة" if saved_imgs else "مرفق")
    user_msg = {
        "role": "user",
        "timestamp_utc": _utc_now(),
        "mode_label": "المستخدم",
        "content": user_display_text,
        "images": saved_imgs,
        "geo_points": parsed_geo,
    }
    active_sess["messages"].append(user_msg)
    if len(active_sess["messages"]) == 2:
        active_sess["title"] = user_display_text[:34] or active_sess["title"]

    with st.chat_message("user"):
        st.markdown(user_display_text)
        for img_p in saved_imgs:
            st.image(img_p, width=320)
        if parsed_geo:
            st.map([{"lat": p["lat"], "lon": p["lon"]} for p in parsed_geo], zoom=10)

    with st.chat_message("assistant"):
        with st.spinner("..."):
            try:
                internal_out = console.execute_command(user_display_text)
            except Exception as exc:
                internal_out = {
                    "command": user_display_text,
                    "action": "resilient_fallback",
                    "mode": "mock",
                    "fallback_error": str(exc)[:180],
                }

            web_results: list[dict[str, str]] | None = None
            if should_search_web(user_display_text):
                web_results = search_web_free(user_display_text, max_results=4)

            generated_imgs: list[str] = []
            gen_source = ""
            if _wants_image_generation(user_display_text):
                g_path, gen_source = _generate_image_for_chat(
                    user_display_text,
                    parsed_geo,
                    api_key=clean_key,
                    base_url=clean_base,
                    allow_gemini=effective_use_gemini,
                )
                generated_imgs.append(g_path)

            if ("خريطة" in user_display_text.lower() or "إحداثيات" in user_display_text.lower()) and not parsed_geo:
                parsed_geo = [{"name": "موقع الرصد", "lat": 15.3694, "lon": 44.1910}]

            target_evo_file = should_evolve_file(user_display_text)
            used_mode = "بدون Gemini"

            if effective_use_gemini and clean_key:
                used_mode = f"بشراكة Gemini ({clean_model})"
                if target_evo_file:
                    web_summary = ""
                    if web_results:
                        web_summary = "\nنتائج البحث:\n" + "\n".join(
                            f"- {r.get('title', '')}: {r.get('snippet', '')}"
                            for r in web_results
                            if isinstance(r, dict)
                        )
                    guarded_goal = (
                        f"{user_display_text}{web_summary}\n"
                        f"[قيد صارم: ركّز على الملف {target_evo_file} فقط، ويُمنع منعاً باتاً تعديل app.py أو أي ملف واجهة]."
                    )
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
                    web_ctx = (
                        "\nنتائج البحث:\n" + json.dumps(web_results, ensure_ascii=False)
                        if web_results
                        else ""
                    )
                    geo_ctx = (
                        "\nالإحداثيات:\n" + json.dumps(parsed_geo, ensure_ascii=False)
                        if parsed_geo
                        else ""
                    )
                    img_ctx = (
                        f"\nتم إرفاق {len(saved_imgs)} صورة من المستخدم."
                        if saved_imgs
                        else ""
                    )
                    sys_prompt = (
                        "أنت مساعد ذكي واضح وعملي بأسلوب يشبه Gemini لمنظومة GeoLink AI. "
                        f"إحصاءات التطور: ورديات={report.get('total_shifts_completed', 0)}، "
                        f"تمارين={report.get('cumulative_drills', 0)}، عوائق={report.get('cumulative_obstacles_bypassed', 0)}."
                        f"{web_ctx}{geo_ctx}{img_ctx}\n"
                        "أجب بالعربية بوضوح ومباشرة دون حشو."
                    )
                    gw_res = gateway.generate(
                        prompt=user_display_text,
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
                        used_mode = "بدون Gemini (احتياطي)"
                        reply = (
                            f"تعذّر الاتصال عبر المزود (`{gw_res.get('error', '')}`)؛ تم التحويل للمسار المحلي.\n\n"
                            + build_no_gemini_reply(
                                user_display_text,
                                internal_out,
                                web_results=web_results,
                                geo_points=parsed_geo,
                                has_image=bool(saved_imgs),
                            )
                        )
            else:
                reply = build_no_gemini_reply(
                    user_display_text,
                    internal_out,
                    web_results=web_results,
                    geo_points=parsed_geo,
                    has_image=bool(saved_imgs),
                )

            if generated_imgs and gen_source:
                reply += f"\n\n*مصدر الصورة المولّدة: {gen_source}*"

            st.markdown(reply)
            for g_img in generated_imgs:
                if os.path.exists(g_img):
                    st.image(g_img, use_container_width=True)
                    with open(g_img, "rb") as f_g:
                        st.download_button(
                            "تنزيل الصورة المولّدة",
                            data=f_g.read(),
                            file_name=os.path.basename(g_img),
                            mime="image/png",
                            key=f"dl_new_{os.path.basename(g_img)}",
                        )
            if parsed_geo:
                st.map([{"lat": p["lat"], "lon": p["lon"]} for p in parsed_geo], zoom=10)

            assistant_msg = {
                "role": "assistant",
                "timestamp_utc": _utc_now(),
                "mode_label": used_mode,
                "content": reply,
                "images": generated_imgs,
                "geo_points": parsed_geo,
            }
            active_sess["messages"].append(assistant_msg)
            _persist_sessions_to_disk(st.session_state.sessions, active_sess["id"])
            _sync_checkpoint_to_memory(used_mode, user_display_text)
