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
    """Build the explicitly enabled governed runtime or return None for legacy mode.

    API and math currently use separate registries. Enabling both is rejected
    instead of exposing ungoverned functions or silently disabling one runtime.
    """
    api_enabled = _enabled(environ, "GEOLINK_ENABLE_GOVERNED_API_TOOLS")
    math_enabled = _enabled(environ, "GEOLINK_ENABLE_GOVERNED_MATH_TOOLS")
    if api_enabled and math_enabled:
        raise ValueError(
            "Governed API and math tools currently require separate runtime registries; "
            "enable only one until the unified registry migration is complete."
        )
    if not api_enabled and not math_enabled:
        return None
    if api_enabled:
        from api_runtime_factory import build_governed_api_runtime

        executor, tools, audit_store, binding = build_governed_api_runtime(
            api_integration=api_integration,
            approval_store=approval_store,
            environ=environ,
        )
        return executor, tools, audit_store, {"mode": "api", "binding": binding}
    from agent_tool_runtime_factory import build_governed_math_runtime

    executor, tools, audit_store = build_governed_math_runtime(
        approval_store=approval_store,
        audit_store_path=str(environ.get(
            "GEOLINK_TOOL_AUDIT_SQLITE_PATH",
            "workspace_data/tool_audit.sqlite3",
        )),
    )
    return executor, tools, audit_store, {"mode": "math"}
