import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse
from urllib.error import HTTPError
from urllib.request import Request, HTTPRedirectHandler, build_opener
import ipaddress
import socket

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
    """Read a bounded CSV/JSON/TXT/image file from an explicitly allowed workspace root."""
    if not file_path or not isinstance(file_path, str):
        return {"ok": False, "error": "مسار الملف file_path مطلوب."}

    # Resolve the final target before checking containment so symlinks cannot
    # escape an approved workspace directory.
    raw_roots = os.getenv("GEOLINK_ALLOWED_FILE_ROOTS", "").strip()
    if raw_roots:
        configured_roots = [item.strip() for item in raw_roots.split(os.pathsep) if item.strip()]
    else:
        configured_roots = ["workspace_data", str(Path(os.getenv("TMPDIR", "/tmp")) / "geolink_uploads")]
    try:
        allowed_roots = [Path(item).expanduser().resolve() for item in configured_roots]
        path = Path(file_path.strip()).expanduser().resolve(strict=True)
        if not path.is_file() or not any(path == root or root in path.parents for root in allowed_roots):
            return {"ok": False, "error": "مسار الملف خارج مجلدات العمل المصرح بها."}
        if path.stat().st_size > 5 * 1024 * 1024:
            return {"ok": False, "error": "حجم الملف يتجاوز الحد المسموح (5 MiB)."}
    except (OSError, RuntimeError, ValueError):
        return {"ok": False, "error": "تعذر الوصول إلى الملف ضمن حدود مساحة العمل."}

    safe_limit = max(1, min(int(max_rows or 100), 500))
    suffix = path.suffix.lower()
    if suffix not in {".csv", ".json", ".txt", ".png", ".jpg", ".jpeg", ".webp"}:
        return {"ok": False, "error": "نوع الملف غير مدعوم."}

    if suffix in (".png", ".jpg", ".jpeg", ".webp"):
        return {
            "ok": True,
            "format": "image",
            "image_path": str(path),
            "size_bytes": path.stat().st_size,
        }

    try:
        if suffix == ".csv":
            df = pd.read_csv(path, nrows=safe_limit)
            return {
                "ok": True,
                "format": "csv",
                "total_rows": None,
                "columns": [str(c) for c in df.columns],
                "sample_rows": df.to_dict(orient="records"),
                "truncated": True,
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
        return {"ok": False, "error": f"تعذر قراءة الملف ({type(exc).__name__})."}


def call_rest_api(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    payload: Optional[Dict[str, Any]] = None,
    timeout_sec: int = 15,
) -> Dict[str, Any]:
    """ينفذ طلب HTTPS إلى نطاق موثوق ومصرح به فقط، مع حدود للوقت والحجم ومنع التحويلات."""
    if not url or not isinstance(url, str):
        return {"ok": False, "error": "الرابط url مطلوب."}

    try:
        parsed = urlparse(url.strip())
        host = (parsed.hostname or "").lower().rstrip(".")
        if (
            parsed.scheme != "https"
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
        ):
            return {"ok": False, "error": "يُسمح بروابط HTTPS صريحة فقط، دون بيانات اعتماد أو أجزاء URL."}

        allowed_hosts = {
            item.strip().lower().rstrip(".")
            for item in os.getenv("GEOLINK_ALLOWED_API_HOSTS", "").split(",")
            if item.strip()
        }
        if not allowed_hosts or host not in allowed_hosts:
            return {"ok": False, "error": "النطاق غير مصرح به. أضفه صراحةً إلى GEOLINK_ALLOWED_API_HOSTS."}

        # Fail closed if DNS cannot be resolved or any answer is not globally routable.
        try:
            addresses = {
                item[4][0]
                for item in socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
            }
        except OSError:
            return {"ok": False, "error": "تعذر التحقق من عنوان النطاق."}
        if not addresses or any(not ipaddress.ip_address(addr).is_global for addr in addresses):
            return {"ok": False, "error": "رُفض النطاق لأنه يحل إلى عنوان IP غير عام أو غير آمن."}

        clean_method = (method or "GET").strip().upper()
        if clean_method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            return {"ok": False, "error": f"طريقة HTTP غير مدعومة: {clean_method}."}

        req_headers: Dict[str, str] = {"User-Agent": "GeoLink-AI/1.0"}
        if isinstance(headers, dict):
            for key, value in headers.items():
                if isinstance(key, str) and isinstance(value, str):
                    if key.lower() in ("host", "connection", "content-length", "transfer-encoding"):
                        return {"ok": False, "error": "رُفض ترويس HTTP محجوز."}
                    req_headers[key] = value

        data_bytes: Optional[bytes] = None
        if payload is not None and clean_method != "GET":
            data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if len(data_bytes) > 256 * 1024:
                return {"ok": False, "error": "حجم الطلب يتجاوز الحد المسموح."}
            req_headers.setdefault("Content-Type", "application/json; charset=utf-8")

        safe_timeout = max(3, min(int(timeout_sec or 15), 30))
        request = Request(
            url=url.strip(),
            data=data_bytes,
            headers=req_headers,
            method=clean_method,
        )

        class _NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, response_headers, new_url):
                return None

        opener = build_opener(_NoRedirect())
        try:
            with opener.open(request, timeout=safe_timeout) as response:
                status_code = response.getcode()
                raw_body = response.read(1_048_577)
        except HTTPError as exc:
            # Redirects and HTTP errors are deliberately not followed or returned verbatim.
            if 300 <= exc.code < 400:
                return {"ok": False, "status_code": exc.code, "error": "رُفضت إعادة توجيه HTTP."}
            return {"ok": False, "status_code": exc.code, "error": "أعاد الخادم المستهدف استجابة HTTP غير ناجحة."}

        if len(raw_body) > 1_048_576:
            return {"ok": False, "error": "تجاوز رد API الحد الأقصى المسموح للحجم."}
        body_text = raw_body.decode("utf-8", errors="replace")
        try:
            parsed_body: Any = json.loads(body_text)
        except (ValueError, TypeError):
            parsed_body = body_text[:4000]

        return {"ok": True, "status_code": status_code, "data": parsed_body}
    except Exception as exc:
        return {"ok": False, "error": f"فشل استدعاء واجهة API ({type(exc).__name__})."}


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
