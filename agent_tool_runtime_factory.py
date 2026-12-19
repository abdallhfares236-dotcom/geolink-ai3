"""Build the application's reviewed, fail-closed agent tool runtime."""
from __future__ import annotations

import inspect
import types as pytypes
from typing import Any, Callable, get_args, get_origin, get_type_hints

from approval_store import ApprovalStore
from tool_audit_store import ToolAuditStore
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


_SAFE_TOOL_NAMES = {
    "describe_numeric_series",
    "compute_slope_factor_of_safety",
    "evaluate_linear_expression",
}
_SENSITIVE_TOOL_NAMES = {
    "inspect_database_schema",
    "query_sql_database",
    "read_tabular_or_json_file",
    "call_rest_api",
    "generate_image_file",
}


def _json_type(annotation: Any) -> str:
    if annotation in (str,):
        return "string"
    if annotation in (int,):
        return "integer"
    if annotation in (float,):
        return "number"
    if annotation in (bool,):
        return "boolean"
    origin = get_origin(annotation)
    if origin in (list, tuple, set):
        return "array"
    if origin in (dict,):
        return "object"
    if origin in (pytypes.UnionType,):
        choices = [item for item in get_args(annotation) if item is not type(None)]
        return _json_type(choices[0]) if choices else "null"
    # typing.Union / Optional
    if str(origin) == "typing.Union":
        choices = [item for item in get_args(annotation) if item is not type(None)]
        return _json_type(choices[0]) if choices else "null"
    return "object"


def _definition_for(fn: Callable[..., Any], *, skill: bool = False) -> ToolDefinition:
    try:
        signature = inspect.signature(fn)
        hints = get_type_hints(fn)
    except Exception:
        signature = inspect.signature(fn)
        hints = {}
    properties: dict[str, dict[str, Any]] = {}
    required: list[str] = []
    for name, parameter in signature.parameters.items():
        if name in {"self", "cls"} or parameter.kind in (
            inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD
        ):
            continue
        annotation = hints.get(name, parameter.annotation)
        properties[name] = {"type": _json_type(annotation)}
        if parameter.default is inspect.Parameter.empty:
            required.append(name)
    if skill:
        permission, requires_approval = "propose_change", True
        description = (inspect.getdoc(fn) or "Approved custom GeoLink skill")[:500]
    elif fn.__name__ in _SAFE_TOOL_NAMES:
        permission, requires_approval = "execute_safe", False
        description = (inspect.getdoc(fn) or fn.__name__)[:500]
    elif fn.__name__ in _SENSITIVE_TOOL_NAMES:
        if fn.__name__ == "generate_image_file":
            # Billing remains locked even after human approval until a verified
            # price quote and enforceable project budget are connected.
            permission, requires_approval = "approve_sensitive", True
        else:
            permission, requires_approval = (
                ("propose_change", True) if fn.__name__ == "call_rest_api"
                else ("read", True)
            )
        description = (inspect.getdoc(fn) or fn.__name__)[:500]
    else:
        # Unknown or newly-added callables never inherit a permissive policy.
        permission, requires_approval = "propose_change", True
        description = (inspect.getdoc(fn) or "Unclassified tool; explicit approval required")[:500]
    return ToolDefinition(
        name=fn.__name__,
        description=description,
        input_schema={
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
        permission=permission,
        requires_approval=requires_approval,
        idempotent=False,
    )


def build_agent_tool_runtime(
    *,
    tools: list[Callable[..., Any]],
    skill_registry: Any | None = None,
    audit_database_path: str = "workspace_data/tool_audit.sqlite3",
    approval_database_path: str = "workspace_data/tool_approvals.sqlite3",
    audit_store: Any | None = None,
    approval_store: Any | None = None,
) -> ToolExecutionEngine:
    """Register all exposed callables; unknown/sensitive tools require durable approval."""
    registry = ToolRegistry()
    seen: set[str] = set()
    candidates: list[tuple[Callable[..., Any], bool]] = []
    candidates.extend((fn, False) for fn in tools if callable(fn))
    if skill_registry is not None:
        for role in ("general", "coder", "researcher", "ui_builder", "tester"):
            for fn in skill_registry.get_callable_skills_for_role(role):
                if callable(fn):
                    candidates.append((fn, True))
    for fn, is_skill in candidates:
        name = getattr(fn, "__name__", None)
        if not isinstance(name, str) or name in seen:
            continue
        seen.add(name)
        registry.register(_definition_for(fn, skill=is_skill), handler=fn)

    return ToolExecutionEngine(
        registry,
        mode="live",
        audit_store=audit_store if audit_store is not None else ToolAuditStore(audit_database_path),
        approval_store=approval_store if approval_store is not None else ApprovalStore(approval_database_path),
    )
