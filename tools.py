import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional
import http.client
import ipaddress
import re
import socket
import ssl
from urllib.parse import parse_qsl, unquote, urlparse

import pandas as pd
from google import genai
from google.genai import types
from database_connection_registry import inspect_database_schema, list_database_connections, query_sql_database
def read_tabular_or_json_file(file_path: str, max_rows: int = 100) -> Dict[str, Any]:
    """Read a bounded data/image file only from explicitly allowed workspace roots."""
    if not file_path or not isinstance(file_path, str):
        return {"ok": False, "error": "مسار الملف file_path مطلوب."}

    raw_roots = os.getenv("GEOLINK_ALLOWED_FILE_ROOTS", "").strip()
    configured_roots = (
        [item.strip() for item in raw_roots.split(os.pathsep) if item.strip()]
        if raw_roots else [
            "workspace_data",
            str(Path(os.getenv("TMPDIR", "/tmp")) / "geolink_uploads"),
        ]
    )
    try:
        allowed_roots = [Path(item).expanduser().resolve() for item in configured_roots]
        path = Path(file_path.strip()).expanduser().resolve(strict=True)
        if not path.is_file() or not any(path == root or root in path.parents for root in allowed_roots):
            return {"ok": False, "error": "مسار الملف خارج مجلدات العمل المصرح بها."}
        if path.stat().st_size > 5 * 1024 * 1024:
            return {"ok": False, "error": "حجم الملف يتجاوز الحد المسموح (5 MiB)."}
    except (OSError, RuntimeError, ValueError):
        return {"ok": False, "error": "تعذر الوصول إلى الملف ضمن حدود مساحة العمل."}

    try:
        safe_limit = max(1, min(int(max_rows or 100), 500))
    except (TypeError, ValueError, OverflowError):
        return {"ok": False, "error": "max_rows يجب أن يكون عدداً صحيحاً صالحاً."}

    suffix = path.suffix.lower()
    if suffix not in {".csv", ".json", ".txt", ".png", ".jpg", ".jpeg", ".webp"}:
        return {"ok": False, "error": "نوع الملف غير مدعوم."}
    if suffix in {".png", ".jpg", ".jpeg", ".webp"}:
        return {"ok": True, "format": "image", "image_path": str(path), "size_bytes": path.stat().st_size}

    try:
        if suffix == ".csv":
            df = pd.read_csv(path)
            return {"ok": True, "format": "csv", "total_rows": int(len(df)),
                    "columns": [str(c) for c in df.columns],
                    "sample_rows": df.head(safe_limit).to_dict(orient="records")}
        if suffix == ".json":
            parsed = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(parsed, list):
                return {"ok": True, "format": "json_list", "total_items": len(parsed),
                        "sample_items": parsed[:safe_limit]}
            if isinstance(parsed, dict):
                keys = list(parsed.keys())
                return {"ok": True, "format": "json_object", "keys": keys,
                        "preview": {key: parsed[key] for key in keys[:safe_limit]}}
            return {"ok": True, "format": "json_value", "value": parsed}
        content = path.read_text(encoding="utf-8")
        return {"ok": True, "format": "text", "length": len(content), "preview": content[:4000]}
    except Exception as exc:
        return {"ok": False, "error": f"تعذر قراءة الملف ({type(exc).__name__})."}


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection pinned to a previously validated IP while retaining TLS hostname checks."""

    def __init__(self, host: str, port: int, pinned_ip: str, timeout: int):
        super().__init__(host, port=port, timeout=timeout, context=ssl.create_default_context())
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        raw_socket = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw_socket, server_hostname=self.host)


def call_rest_api(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    payload: Optional[Dict[str, Any]] = None,
    timeout_sec: int = 15,
) -> Dict[str, Any]:
    """Read-only HTTPS GET to an exact allowlisted host, pinned to validated public DNS."""
    if not url or not isinstance(url, str):
        return {"ok": False, "error": "الرابط url مطلوب."}
    if any(ord(char) < 32 or ord(char) == 127 for char in url):
        return {"ok": False, "error": "رابط URL يحتوي على محارف تحكم غير مسموحة."}
    connection = None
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
        try:
            port = parsed.port if parsed.port is not None else 443
        except ValueError:
            return {"ok": False, "error": "منفذ HTTPS غير صالح."}
        if port != 443:
            return {"ok": False, "error": "موصل REST العام يدعم المنفذ 443 فقط؛ استخدم موصلًا مراجعًا للمنافذ الأخرى."}

        allowed_hosts = {
            item.strip().lower().rstrip(".")
            for item in os.getenv("GEOLINK_ALLOWED_API_HOSTS", "").split(",")
            if item.strip()
        }
        if not allowed_hosts or host not in allowed_hosts:
            return {"ok": False, "error": "النطاق غير مصرح به ضمن قائمة السماح الدقيقة."}

        try:
            ipaddress.ip_address(host)
            return {"ok": False, "error": "يجب استخدام اسم نطاق مصرح به وليس عنوان IP مباشرًا."}
        except ValueError:
            pass

        for key, _value in parse_qsl(parsed.query, keep_blank_values=True):
            if any(marker in key.lower() for marker in ("token", "secret", "password", "api_key", "api-key", "apikey", "authorization", "auth", "signature", "access_key", "access-key")):
                return {"ok": False, "error": "لا يسمح بتمرير بيانات اعتماد داخل query string."}

        decoded_path = parsed.path or "/"
        for _ in range(3):
            if re.search(r"(?i)%2e|%2f|%5c|%0d|%0a", decoded_path):
                return {"ok": False, "error": "مسار URL يحتوي على مقاطع اجتياز غير مسموحة."}
            decoded_path = unquote(decoded_path)
        if (re.search(r"(?i)%2e|%2f|%5c|%0d|%0a", decoded_path)
                or any(part in {".", ".."} for part in decoded_path.split("/"))
                or "\\" in decoded_path):
            return {"ok": False, "error": "مسار URL يحتوي على مقاطع اجتياز غير مسموحة."}

        # Resolve once, reject every unsafe answer, and pin the socket to one
        # validated public address to close the DNS-rebinding time-of-check gap.
        try:
            addresses = sorted({
                item[4][0]
                for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            })
        except OSError:
            return {"ok": False, "error": "تعذر التحقق من عنوان النطاق."}
        if not addresses or any(not ipaddress.ip_address(addr).is_global for addr in addresses):
            return {"ok": False, "error": "رُفض النطاق لأنه يحل إلى عنوان IP غير عام أو غير آمن."}

        clean_method = (method or "GET").strip().upper()
        if clean_method != "GET":
            return {"ok": False, "error": "طلبات التعديل POST/PUT/PATCH/DELETE تتطلب موصلًا مراجعًا وموافقة دائمة."}
        if payload is not None:
            return {"ok": False, "error": "موصل REST العام للقراءة فقط ولا يقبل payload."}
        if headers is not None and not isinstance(headers, dict):
            return {"ok": False, "error": "ترويسات HTTP يجب أن تكون كائنًا صالحًا."}

        safe_header_names = {"accept", "accept-language", "if-none-match", "if-modified-since", "range"}
        req_headers: Dict[str, str] = {"User-Agent": "GeoLink-AI/1.0", "Accept": "application/json"}
        for key, value in (headers or {}).items():
            if not isinstance(key, str) or not isinstance(value, str):
                return {"ok": False, "error": "ترويسة HTTP غير صالحة."}
            clean_key = key.strip().lower()
            if clean_key not in safe_header_names:
                return {"ok": False, "error": "ترويسة HTTP غير مسموحة؛ بيانات الاعتماد والترويسات المخصصة محظورة."}
            if any(ord(char) < 32 or ord(char) == 127 for char in value):
                return {"ok": False, "error": "قيمة ترويسة HTTP تحتوي على محارف تحكم."}
            req_headers[key.strip()] = value

        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, int):
            return {"ok": False, "error": "timeout_sec يجب أن يكون عددًا صحيحًا."}
        safe_timeout = max(3, min(timeout_sec, 15))
        connection = _PinnedHTTPSConnection(host, port, addresses[0], safe_timeout)
        request_target = parsed.path or "/"
        if parsed.query:
            request_target += "?" + parsed.query
        connection.request("GET", request_target, headers=req_headers)
        response = connection.getresponse()
        status_code = int(response.status)
        if 300 <= status_code < 400:
            return {"ok": False, "status_code": status_code, "error": "رُفضت إعادة توجيه HTTP."}
        raw_body = response.read(1_048_577)
        if len(raw_body) > 1_048_576:
            return {"ok": False, "error": "تجاوز رد API الحد الأقصى المسموح للحجم."}
        if status_code >= 400:
            return {"ok": False, "status_code": status_code, "error": "أعاد الخادم المستهدف استجابة HTTP غير ناجحة."}
        body_text = raw_body.decode("utf-8", errors="replace")
        try:
            parsed_body: Any = json.loads(body_text)
        except (ValueError, TypeError):
            parsed_body = body_text[:4000]
        return {"ok": True, "status_code": status_code, "data": parsed_body}
    except Exception as exc:
        return {"ok": False, "error": f"فشل استدعاء واجهة API ({type(exc).__name__})."}
    finally:
        if connection is not None:
            connection.close()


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
    list_database_connections,
    inspect_database_schema,
    query_sql_database,
    read_tabular_or_json_file,
    call_rest_api,
    generate_image_file,
]
