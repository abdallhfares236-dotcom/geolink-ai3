"""Safe slash-command surface for declarative OpenAPI discovery in chat."""
from __future__ import annotations

import json
from typing import Any

from api_integration_engine import ApiIntegrationEngine, OpenAPIDiscoveryError

_MAX_SPEC_BYTES = 512 * 1024


def handle_api_chat_command(prompt: str, engine: ApiIntegrationEngine) -> str | None:
    """Handle /api-tools and /openapi-preview without enabling live API execution."""
    if not isinstance(prompt, str) or not isinstance(engine, ApiIntegrationEngine):
        return None
    command, _, remainder = prompt.strip().partition(" ")
    command = command.lower()
    if command == "/api-tools":
        tools = engine.list_tools()
        if not tools:
            return "لا توجد عقود OpenAPI محفوظة. أرسل /openapi-preview || {JSON} لمعاينة مواصفة OpenAPI وتسجيل عقودها."
        rows = []
        for item in tools[:200]:
            approval = "يتطلب موافقة بشرية" if item.get("requires_approval") else "قراءة دون موافقة"
            rows.append("- `{}` — {} — {}".format(item.get("name", "unknown"), item.get("permission", "unknown"), approval))
        return "العقود المكتشفة والمسجلة (تعريفية فقط، لا تنفذ اتصالات HTTP):\n" + "\n".join(rows)
    if command != "/openapi-preview":
        return None
    raw = remainder.strip()
    if raw.startswith("||"):
        raw = raw[2:].strip()
    if not raw:
        return "أرفق JSON بعد /openapi-preview لمعاينة مواصفة OpenAPI."
    if len(raw.encode("utf-8")) > _MAX_SPEC_BYTES:
        return "رُفضت المواصفة: تجاوزت الحد الأقصى البالغ 512 KiB."
    try:
        document: Any = json.loads(raw)
        report = engine.preview_and_register(document)
    except (json.JSONDecodeError, OpenAPIDiscoveryError, TypeError, ValueError) as exc:
        return "رُفضت مواصفة OpenAPI: {}: {}".format(type(exc).__name__, str(exc)[:200])
    names = report.get("registered_tools", [])
    listed = ", ".join("`{}`".format(name) for name in names[:200])
    return (
        "اكتشاف OpenAPI ناجح: {} عملية، الإصدار {}.\n".format(report.get("operation_count", 0), report.get("openapi_version", "غير محدد"))
        + "الأدوات المسجلة: {}.\n".format(listed)
        + "الحالة: عقود تعريفية فقط؛ لم تُنشأ موصلات HTTP حية ولم تُقرأ أسرار ولم يُنفذ أي طلب خارجي."
    )
