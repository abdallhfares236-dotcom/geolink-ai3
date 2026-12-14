import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse
from urllib.request import Request, urlopen

import pandas as pd
from sqlalchemy import create_engine, inspect, text
from google import genai
from google.genai import types


def inspect_database_schema(db_url: str) -> Dict[str, Any]:
    """يفحص جداول قاعدة البيانات وأعمدتها عبر رابط اتصال SQLAlchemy دون تعديل البيانات."""
    if not db_url or not isinstance(db_url, str):
        return {"ok": False, "error": "رابط الاتصال بقاعدة البيانات db_url مطلوب."}

    try:
        engine = create_engine(db_url.strip())
        inspector = inspect(engine)
        tables_info: Dict[str, List[Dict[str, str]]] = {}

        for table_name in inspector.get_table_names():
            cols = []
            for col in inspector.get_columns(table_name):
                cols.append(
                    {
                        "name": str(col.get("name", "")),
                        "type": str(col.get("type", "")),
                    }
                )
            tables_info[table_name] = cols

        engine.dispose()
        return {
            "ok": True,
            "table_count": len(tables_info),
            "tables": tables_info,
        }
    except Exception as exc:
        return {"ok": False, "error": f"تعذر فحص مخطط قاعدة البيانات: {exc}"}


def query_sql_database(db_url: str, sql_query: str, max_rows: int = 100) -> Dict[str, Any]:
    """ينفّذ استعلام قراءة SELECT فقط على قاعدة بيانات عبر SQLAlchemy ويعيد النتائج."""
    if not db_url or not isinstance(db_url, str):
        return {"ok": False, "error": "رابط الاتصال بقاعدة البيانات db_url مطلوب."}

    clean_sql = (sql_query or "").strip()
    if not clean_sql:
        return {"ok": False, "error": "الاستعلام SQL فارغ."}

    normalized = clean_sql.lstrip("(").lstrip().upper()
    if not (normalized.startswith("SELECT") or normalized.startswith("WITH")):
        return {
            "ok": False,
            "error": "لأسباب أمنية، يُسمح باستعلامات القراءة SELECT أو WITH فقط.",
        }

    forbidden_keywords = (
        "INSERT ",
        "UPDATE ",
        "DELETE ",
        "DROP ",
        "ALTER ",
        "TRUNCATE ",
        "CREATE ",
        "REPLACE ",
        "ATTACH ",
    )
    upper_sql = f" {normalized} "
    if any(kw in upper_sql for kw in forbidden_keywords):
        return {
            "ok": False,
            "error": "تم رفض الاستعلام لاحتوائه على أوامر تعديل أو هيكلة غير مسموحة.",
        }

    safe_limit = max(1, min(int(max_rows or 100), 500))

    try:
        engine = create_engine(db_url.strip())
        with engine.connect() as conn:
            result = conn.execute(text(clean_sql))
            columns = list(result.keys())
            rows_raw = result.fetchmany(safe_limit)
            rows = [dict(zip(columns, row)) for row in rows_raw]
        engine.dispose()

        return {
            "ok": True,
            "row_count": len(rows),
            "columns": columns,
            "rows": rows,
        }
    except Exception as exc:
        return {"ok": False, "error": f"فشل تنفيذ استعلام SQL: {exc}"}


def read_tabular_or_json_file(file_path: str, max_rows: int = 100) -> Dict[str, Any]:
    """يقرأ ملف CSV أو JSON أو TXT أو صورة ويعيد ملخصاً أو مسار الصورة."""
    if not file_path or not isinstance(file_path, str):
        return {"ok": False, "error": "مسار الملف file_path مطلوب."}

    path = Path(file_path.strip())
    if not path.exists() or not path.is_file():
        return {"ok": False, "error": f"الملف غير موجود: {file_path}"}

    safe_limit = max(1, min(int(max_rows or 100), 500))
    suffix = path.suffix.lower()

    if suffix in (".png", ".jpg", ".jpeg", ".webp"):
        return {
            "ok": True,
            "format": "image",
            "image_path": str(path),
            "size_bytes": path.stat().st_size,
        }

    try:
        if suffix == ".csv":
            df = pd.read_csv(path)
            records = df.head(safe_limit).to_dict(orient="records")
            return {
                "ok": True,
                "format": "csv",
                "total_rows": int(len(df)),
                "columns": [str(c) for c in df.columns],
                "sample_rows": records,
            }
        if suffix == ".json":
            raw_text = path.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
            if isinstance(parsed, list):
                return {
                    "ok": True,
                    "format": "json_list",
                    "total_items": len(parsed),
                    "sample_items": parsed[:safe_limit],
                }
            if isinstance(parsed, dict):
                keys = list(parsed.keys())
                preview = {k: parsed[k] for k in keys[: min(len(keys), safe_limit)]}
                return {
                    "ok": True,
                    "format": "json_object",
                    "keys": keys,
                    "preview": preview,
                }
            return {"ok": True, "format": "json_value", "value": parsed}

        content = path.read_text(encoding="utf-8")
        return {
            "ok": True,
            "format": "text",
            "length": len(content),
            "preview": content[:4000],
        }
    except Exception as exc:
        return {"ok": False, "error": f"تعذر قراءة الملف: {exc}"}


def call_rest_api(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    payload: Optional[Dict[str, Any]] = None,
    timeout_sec: int = 15,
) -> Dict[str, Any]:
    """يرسل طلباً خارجياً إلى واجهة REST API ويعيد الاستجابة المهيكلة."""
    if not url or not isinstance(url, str):
        return {"ok": False, "error": "الرابط url مطلوب."}

    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {"ok": False, "error": "الرابط يجب أن يبدأ بـ http:// أو https:// ويحتوي على نطاق صالح."}

    clean_method = (method or "GET").strip().upper()
    if clean_method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        return {"ok": False, "error": f"الطريقة HTTP '{clean_method}' غير مدعومة."}

    req_headers: Dict[str, str] = {"User-Agent": "GeoLink-AI/1.0"}
    if isinstance(headers, dict):
        for k, v in headers.items():
            if isinstance(k, str) and isinstance(v, str):
                req_headers[k] = v

    data_bytes: Optional[bytes] = None
    if payload is not None and clean_method != "GET":
        req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
        data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    safe_timeout = max(3, min(int(timeout_sec or 15), 60))

    try:
        request = Request(url=url.strip(), data=data_bytes, headers=req_headers, method=clean_method)
        with urlopen(request, timeout=safe_timeout) as response:
            status_code = response.getcode()
            body_text = response.read().decode("utf-8", errors="replace")

        try:
            parsed_body: Any = json.loads(body_text)
        except Exception:
            parsed_body = body_text[:4000]

        return {
            "ok": True,
            "status_code": status_code,
            "data": parsed_body,
        }
    except Exception as exc:
        return {"ok": False, "error": f"فشل استدعاء واجهة API: {exc}"}


def generate_image_file(
    prompt: str,
    output_path: str = "workspace_data/generated_image.png",
    aspect_ratio: str = "1:1",
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """يولّد صورة من وصف نصي عبر google-genai ويحفظها ويعيد مسارها."""
    clean_prompt = (prompt or "").strip() if isinstance(prompt, str) else ""
    if not clean_prompt:
        return {"ok": False, "error": "الوصف النصي prompt مطلوب لتوليد الصورة."}

    valid_ratios = {"1:1", "3:4", "4:3", "9:16", "16:9"}
    ratio = (aspect_ratio or "1:1").strip()
    if ratio not in valid_ratios:
        ratio = "1:1"

    try:
        resolved_key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()
        client = genai.Client(api_key=resolved_key) if resolved_key else genai.Client()

        result = client.models.generate_images(
            model="imagen-3.0-generate-002",
            prompt=clean_prompt,
            config=types.GenerateImagesConfig(
                number_of_images=1,
                aspect_ratio=ratio,
            ),
        )

        generated = getattr(result, "generated_images", None) or []
        if not generated:
            return {"ok": False, "error": "لم يُعد النموذج أي صورة."}

        image_obj = getattr(generated[0], "image", None)
        img_bytes = getattr(image_obj, "image_bytes", None)
        if not img_bytes:
            return {"ok": False, "error": "بيانات الصورة المستلمة فارغة."}

        target_str = (output_path or "workspace_data/generated_image.png").strip()
        target_path = Path(target_str)
        if not target_path.suffix:
            target_path = target_path.with_suffix(".png")

        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(img_bytes)

        return {
            "ok": True,
            "image_path": str(target_path),
            "aspect_ratio": ratio,
        }
    except Exception as exc:
        return {"ok": False, "error": f"تعذر توليد الصورة: {exc}"}


CONNECTOR_TOOLS = [
    inspect_database_schema,
    query_sql_database,
    read_tabular_or_json_file,
    call_rest_api,
    generate_image_file,
]
