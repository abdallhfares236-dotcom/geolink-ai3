"""Select one governed chat tool runtime without a legacy-tool downgrade."""
from __future__ import annotations

from typing import Any, Mapping


def _enabled(environ: Mapping[str, str], name: str) -> bool:
    return str(environ.get(name, "false")).strip().lower() in {"1", "true", "yes", "on"}


def build_governed_chat_tool_runtime(
    *,
    api_integration: Any,
    approval_store: Any,
    environ: Mapping[str, str],
) -> tuple[Any, list[Any], Any, dict[str, Any]] | None:
    """Build one shared governed registry for explicitly enabled chat tools.

    When API and math are both enabled, pure math contracts are registered into
    the API integration's registry before its executor is built. This keeps a
    single RBAC, approval, audit, and dispatch boundary for the chat session.
    """
    api_enabled = _enabled(environ, "GEOLINK_ENABLE_GOVERNED_API_TOOLS")
    math_enabled = _enabled(environ, "GEOLINK_ENABLE_GOVERNED_MATH_TOOLS")
    if not api_enabled and not math_enabled:
        return None

    if api_enabled:
        from api_runtime_factory import build_governed_api_runtime

        math_tools: list[Any] = []
        if math_enabled:
            from agent_tool_runtime_factory import register_governed_math_tools
            registry = getattr(api_integration, "registry", None)
            if registry is None:
                raise TypeError("API integration must expose the shared ToolRegistry")
            math_tools = register_governed_math_tools(registry)

        executor, tools, audit_store, binding = build_governed_api_runtime(
            api_integration=api_integration,
            approval_store=approval_store,
            environ=environ,
        )
        tools.extend(math_tools)
        mode = "api+math" if math_enabled else "api"
        return executor, tools, audit_store, {"mode": mode, "binding": binding}

    from agent_tool_runtime_factory import build_governed_math_runtime

    executor, tools, audit_store = build_governed_math_runtime(
        approval_store=approval_store,
        audit_store_path=str(environ.get(
            "GEOLINK_TOOL_AUDIT_SQLITE_PATH",
            "workspace_data/tool_audit.sqlite3",
        )),
    )
    return executor, tools, audit_store, {"mode": "math"}
