"""Bind explicitly reviewed OpenAPI contracts to the governed API executor.

All bindings and secret-reference mappings are deployment-owned configuration.
OpenAPI documents supplied in chat can only create declarative contracts; they
cannot choose a host, credential, or activate a live connector by themselves.
"""
from __future__ import annotations

from dataclasses import fields
import inspect
import json
import re
from typing import Any, Mapping

from safe_api_executor import (
    ApiExecutionDenied,
    ApprovedApiOperation,
    SafeApiExecutor,
    attach_reviewed_api_handler,
)
from tool_runtime import ToolExecutionEngine, ToolRegistry

_SECRET_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}$")
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{1,127}$")
_READ_ROLES = frozenset({"general", "researcher", "coder", "ui_builder", "tester", "admin"})
_WRITE_ROLES = frozenset({"coder", "ui_builder", "admin"})
_TUPLE_FIELDS = ("allowed_hosts", "path_parameters", "query_parameters", "header_parameters")


class EnvironmentSecretResolver:
    """Resolve opaque secret references to environment variables without exposing values."""
    def __init__(self, environ: Mapping[str, str]):
        raw = str(environ.get("GEOLINK_SECRET_BINDINGS_JSON", "{}"))
        try:
            bindings = json.loads(raw)
        except json.JSONDecodeError:
            raise ValueError("GEOLINK_SECRET_BINDINGS_JSON must be valid JSON") from None
        if not isinstance(bindings, dict) or len(bindings) > 100:
            raise ValueError("secret bindings must be an object with at most 100 entries")
        normalized: dict[str, str] = {}
        for ref, env_name in bindings.items():
            if (not isinstance(ref, str) or not _SECRET_REF.fullmatch(ref)
                    or not isinstance(env_name, str) or not _ENV_NAME.fullmatch(env_name)):
                raise ValueError("secret binding contains an invalid reference or environment name")
            normalized[ref] = env_name
        self._bindings = normalized
        self._environ = environ

    def __call__(self, secret_ref: str) -> str:
        env_name = self._bindings.get(secret_ref)
        if not env_name:
            raise ApiExecutionDenied("secret reference is not bound by deployment policy")
        value = self._environ.get(env_name)
        if not isinstance(value, str) or not value.strip():
            raise ApiExecutionDenied("configured API credential is unavailable")
        return value


def _authorized(operation: ApprovedApiOperation, actor_role: str, actor_id: str) -> bool:
    if not isinstance(actor_id, str) or not actor_id.strip():
        return False
    return actor_role in (_READ_ROLES if operation.method.upper() == "GET" else _WRITE_ROLES)


def _load_bindings(environ: Mapping[str, str]) -> list[dict[str, Any]]:
    raw = str(environ.get("GEOLINK_REVIEWED_API_BINDINGS_JSON", "[]"))
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError("GEOLINK_REVIEWED_API_BINDINGS_JSON must be valid JSON") from None
    if not isinstance(payload, list) or len(payload) > 100:
        raise ValueError("reviewed API bindings must be an array with at most 100 entries")
    return payload


def _attach_schema_signature(handler: Any, schema: Mapping[str, Any]) -> None:
    """Expose reviewed JSON Schema as a concrete callable signature for model SDKs."""
    properties = schema.get("properties", {})
    required_value = schema.get("required", [])
    if not isinstance(properties, Mapping) or not isinstance(required_value, (list, tuple)):
        raise ValueError("reviewed API input schema is invalid")
    if any(not isinstance(name, str) for name in required_value):
        raise ValueError("reviewed API schema required fields must be strings")
    required = set(required_value)
    if required - set(properties):
        raise ValueError("reviewed API schema requires an undeclared parameter")
    annotations = {
        "string": str, "integer": int, "number": float,
        "boolean": bool, "array": list, "object": dict,
    }
    parameters = []
    ordered_names = [name for name in properties if name in required]
    ordered_names.extend(name for name in properties if name not in required)
    for name in ordered_names:
        rule = properties[name]
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", name)
                or not isinstance(rule, Mapping)):
            raise ValueError("reviewed API schema contains an invalid parameter")
        annotation = annotations.get(rule.get("type"))
        if annotation is None:
            raise ValueError("reviewed API schema contains an unsupported parameter type")
        parameters.append(inspect.Parameter(
            name, inspect.Parameter.POSITIONAL_OR_KEYWORD,
            default=inspect.Parameter.empty if name in required else None,
            annotation=annotation,
        ))
    handler.__signature__ = inspect.Signature(parameters=parameters)


def build_governed_api_runtime(
    *, api_integration: Any, approval_store: Any, environ: Mapping[str, str],
    audit_store: Any | None = None,
) -> tuple[ToolExecutionEngine, list[Any], Any, dict[str, list[str]]]:
    """Bind deployment-reviewed API operations to the governed chat executor."""
    registry = getattr(api_integration, "registry", None)
    if not isinstance(registry, ToolRegistry):
        raise TypeError("api_integration must expose a ToolRegistry")
    if approval_store is None or not all(callable(getattr(approval_store, name, None))
            for name in ("create_request", "get_or_create_pending_request", "find_approved_request", "consume")):
        raise TypeError("a durable approval store is required for governed API tools")
    if audit_store is None:
        from tool_audit_backend_factory import create_tool_audit_store
        audit_store = create_tool_audit_store(environ)
    if not callable(getattr(audit_store, "record", None)):
        raise TypeError("audit_store must expose record")
    base_tools: list[Any] = []
    binding_result = bind_reviewed_api_operations(registry, base_tools, environ)
    executor = ToolExecutionEngine(
        registry=registry, mode="live",
        approval_store=approval_store, audit_store=audit_store,
    )
    return executor, base_tools, audit_store, binding_result


def bind_reviewed_api_operations(
    registry: ToolRegistry,
    base_tools: list[Any],
    environ: Mapping[str, str],
) -> dict[str, list[str]]:
    """Attach only operations whose contracts were already discovered and reviewed."""
    if not isinstance(registry, ToolRegistry) or not isinstance(base_tools, list):
        raise TypeError("ToolRegistry and mutable base_tools list are required")
    bindings = _load_bindings(environ)
    if not bindings:
        return {"bound": [], "pending_contracts": []}
    secret_resolver = EnvironmentSecretResolver(environ)
    executor = SafeApiExecutor(
        credential_resolver=secret_resolver,
        authorization_check=_authorized,
        # Direct calls without a ToolExecutionEngine context are never approved.
        approval_verifier=lambda *args: False,
    )
    allowed_fields = {item.name for item in fields(ApprovedApiOperation)}
    seen: set[str] = set()
    bound: list[str] = []
    pending: list[str] = []
    for raw in bindings:
        if not isinstance(raw, Mapping) or set(raw) - allowed_fields:
            raise ValueError("reviewed API binding contains unknown fields")
        values = dict(raw)
        for name in _TUPLE_FIELDS:
            if name in values:
                if not isinstance(values[name], list):
                    raise ValueError(f"{name} must be an array")
                values[name] = tuple(values[name])
        try:
            operation = ApprovedApiOperation(**values)
        except TypeError:
            raise ValueError("reviewed API binding is missing required operation fields") from None
        if operation.operation_id in seen:
            raise ValueError("reviewed API operation IDs must be unique")
        seen.add(operation.operation_id)
        registered = registry.get(operation.operation_id)
        if registered is None:
            pending.append(operation.operation_id)
            continue
        if registered.handler is not None:
            if getattr(registered.handler, "__geolink_api_operation_id__", None) == operation.operation_id:
                # The registry can outlive a chat engine (for example, Streamlit
                # creates a fresh engine when the user switches conversations).
                # Re-expose the already-reviewed handler to this engine instead
                # of silently omitting the API tool from subsequent chats.
                if registered.handler not in base_tools:
                    base_tools.append(registered.handler)
                bound.append(operation.operation_id)
                continue
            raise ApiExecutionDenied("reviewed API contract already has a different live handler")
        attach_reviewed_api_handler(registry, executor, operation)
        handler = registry.get(operation.operation_id).handler
        _attach_schema_signature(handler, registered.definition.input_schema)
        handler.__geolink_api_operation_id__ = operation.operation_id
        if handler not in base_tools:
            base_tools.append(handler)
        bound.append(operation.operation_id)
    return {"bound": bound, "pending_contracts": pending}
