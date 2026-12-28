"""Safe OpenAPI discovery and declarative tool registration.

This module parses OpenAPI 3.x documents without network access or code execution.
It registers reviewed operation contracts only; it does not create live HTTP
handlers, store credentials, follow remote references, or invoke API endpoints.
"""
from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import os
from pathlib import Path
import tempfile
import json
import re
from typing import Any, Mapping
from urllib.parse import urlparse

from tool_runtime import ToolDefinition, ToolRegistry


_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")
_METHODS = {"get", "post", "put", "patch", "delete"}
_PARAMETER_TYPES = {"string", "integer", "number", "boolean", "array", "object"}


class OpenAPIDiscoveryError(ValueError):
    """Raised when an OpenAPI document cannot be safely converted to tool contracts."""


@dataclass(frozen=True)
class DiscoveredOperation:
    name: str
    method: str
    path: str
    description: str
    permission: str
    requires_approval: bool
    idempotent: bool
    input_schema: dict[str, Any]


class ApiIntegrationEngine:
    """Preview OpenAPI 3.x operations and register declarative, non-executable tools."""

    @staticmethod
    def _plain_schema(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {key: ApiIntegrationEngine._plain_schema(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [ApiIntegrationEngine._plain_schema(item) for item in value]
        return value

    @classmethod
    def _same_definition(cls, left: ToolDefinition, right: ToolDefinition) -> bool:
        return (
            left.name == right.name
            and left.description == right.description
            and left.permission == right.permission
            and left.requires_approval == right.requires_approval
            and left.idempotent == right.idempotent
            and cls._plain_schema(left.input_schema) == cls._plain_schema(right.input_schema)
        )

    def __init__(self, registry: ToolRegistry | None = None,
                 registry_path: str | Path | None = None) -> None:
        self.registry = registry if registry is not None else ToolRegistry()
        if not isinstance(self.registry, ToolRegistry):
            raise TypeError("registry must be a ToolRegistry")
        self.registry_path = Path(registry_path) if registry_path is not None else None
        self._api_tool_names: set[str] = set()
        if self.registry_path is not None:
            self._load_registry()

    def _load_registry(self) -> None:
        assert self.registry_path is not None
        if not self.registry_path.exists():
            return
        try:
            raw = self.registry_path.read_bytes()
            if len(raw) > 1024 * 1024:
                raise OpenAPIDiscoveryError("persisted API registry exceeds 1 MiB")
            payload = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            raise OpenAPIDiscoveryError("persisted API registry is unreadable or invalid") from None
        if not isinstance(payload, Mapping) or payload.get("version") != 1:
            raise OpenAPIDiscoveryError("persisted API registry version is unsupported")
        items = payload.get("tools")
        if not isinstance(items, list) or len(items) > 200:
            raise OpenAPIDiscoveryError("persisted API registry tool list is invalid")
        staged = ToolRegistry()
        try:
            for item in items:
                if not isinstance(item, Mapping):
                    raise ValueError("tool entry must be an object")
                staged.register(ToolDefinition(
                    name=item["name"], description=item["description"],
                    input_schema=item["input_schema"], permission=item["permission"],
                    requires_approval=item["requires_approval"], idempotent=item["idempotent"],
                ))
        except (KeyError, TypeError, ValueError):
            raise OpenAPIDiscoveryError("persisted API registry contains an invalid tool contract") from None
        for item in staged.list_tools():
            definition = ToolDefinition(
                name=item["name"], description=item["description"],
                input_schema=item["input_schema"], permission=item["permission"],
                requires_approval=item["requires_approval"], idempotent=item["idempotent"],
            )
            existing = self.registry.get(definition.name)
            if existing is None:
                self.registry.register(definition)
            elif not self._same_definition(existing.definition, definition):
                raise OpenAPIDiscoveryError("persisted API contract conflicts with an existing tool")
            self._api_tool_names.add(definition.name)

    def _persist_registry(self) -> None:
        if self.registry_path is None:
            return
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        tools = [
            {key: item[key] for key in (
                "name", "description", "permission", "requires_approval",
                "idempotent", "input_schema"
            )}
            for item in self.registry.list_tools()
            if item["name"] in self._api_tool_names
        ]
        payload = json.dumps({"version": 1, "tools": tools}, ensure_ascii=False,
                             allow_nan=False, sort_keys=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.registry_path.parent,
                prefix=f".{self.registry_path.name}.", suffix=".tmp", delete=False
            ) as handle:
                temp_path = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.registry_path)
        except OSError:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            raise OpenAPIDiscoveryError("could not persist API tool contracts") from None

    def list_tools(self) -> list[dict[str, Any]]:
        """Return only OpenAPI-discovered contracts, not built-in runtime tools."""
        return [item for item in self.registry.list_tools()
                if item["name"] in self._api_tool_names]

    @staticmethod
    def _resolve_ref(document: Mapping[str, Any], ref: str) -> Any:
        if not isinstance(ref, str) or not ref.startswith("#/"):
            raise OpenAPIDiscoveryError("external OpenAPI references are not allowed")
        current: Any = document
        for raw in ref[2:].split("/"):
            token = raw.replace("~1", "/").replace("~0", "~")
            if not isinstance(current, Mapping) or token not in current:
                raise OpenAPIDiscoveryError("OpenAPI reference points to a missing component")
            current = current[token]
        return current

    @classmethod
    def _resolve_local_refs(cls, value: Any, document: Mapping[str, Any],
                            seen: frozenset[str] = frozenset(), depth: int = 0) -> Any:
        if depth > 20:
            raise OpenAPIDiscoveryError("OpenAPI schema nesting exceeds the safe limit")
        if isinstance(value, Mapping):
            if "$ref" in value:
                ref = value.get("$ref")
                if ref in seen:
                    raise OpenAPIDiscoveryError("cyclic OpenAPI references are not supported")
                target = cls._resolve_ref(document, ref)
                if not isinstance(target, Mapping):
                    raise OpenAPIDiscoveryError("OpenAPI reference target must be an object")
                merged = {key: item for key, item in value.items() if key != "$ref"}
                resolved = cls._resolve_local_refs(target, document, seen | {ref}, depth + 1)
                if merged:
                    resolved = {**resolved, **cls._resolve_local_refs(merged, document, seen, depth + 1)}
                return resolved
            return {str(key): cls._resolve_local_refs(item, document, seen, depth + 1)
                    for key, item in value.items()}
        if isinstance(value, list):
            if len(value) > 500:
                raise OpenAPIDiscoveryError("OpenAPI arrays exceed the safe limit")
            return [cls._resolve_local_refs(item, document, seen, depth + 1) for item in value]
        return value

    @staticmethod
    def _validate_servers(servers: Any) -> tuple[str, ...]:
        if servers is None:
            return ()
        if not isinstance(servers, list) or len(servers) > 20:
            raise OpenAPIDiscoveryError("servers must be an array with at most 20 entries")
        normalized: list[str] = []
        for server in servers:
            if not isinstance(server, Mapping) or not isinstance(server.get("url"), str):
                raise OpenAPIDiscoveryError("each server must declare a URL")
            raw = server["url"].strip()
            parsed = urlparse(raw)
            host = (parsed.hostname or "").lower().rstrip(".")
            if parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise OpenAPIDiscoveryError("server URL must not contain credentials, query, or fragment")
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                address = None
            # OpenAPI discovery is metadata-only: reject literal network targets here.
            # The execution gateway must still re-resolve and validate DNS on every request.
            loopback_name = host == "localhost" or host.endswith(".localhost")
            local_suffix = host.endswith((".local", ".internal", ".home.arpa"))
            if address is not None and not (parsed.scheme == "http" and address.is_loopback):
                raise OpenAPIDiscoveryError("API server IP literals are not allowed; use a reviewed DNS hostname")
            if loopback_name and parsed.scheme != "http":
                raise OpenAPIDiscoveryError("localhost API servers are allowed only over HTTP for local development")
            if local_suffix:
                raise OpenAPIDiscoveryError("local or internal DNS suffixes are not allowed for API servers")
            loopback = loopback_name or (address is not None and address.is_loopback)
            if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
                raise OpenAPIDiscoveryError("API servers must use HTTPS; HTTP is allowed only for loopback")
            try:
                port = parsed.port
            except ValueError:
                raise OpenAPIDiscoveryError("server URL port is invalid") from None
            if not host or port is not None and not 1 <= port <= 65535:
                raise OpenAPIDiscoveryError("server URL is invalid")
            normalized.append(raw.rstrip("/"))
        return tuple(normalized)

    @staticmethod
    def _safe_schema(schema: Any) -> dict[str, Any]:
        if not isinstance(schema, Mapping):
            return {"type": "string"}
        unsupported = {"oneOf", "anyOf", "allOf", "not", "discriminator", "additionalProperties"}
        if unsupported.intersection(schema):
            raise OpenAPIDiscoveryError("composed schemas and additionalProperties require a reviewed adapter")
        schema_type = schema.get("type", "object")
        if schema_type not in _PARAMETER_TYPES:
            raise OpenAPIDiscoveryError("unsupported OpenAPI parameter schema type")
        result: dict[str, Any] = {"type": schema_type}
        if "description" in schema and isinstance(schema["description"], str):
            result["description"] = schema["description"][:500]
        if schema_type in {"string", "integer", "number"}:
            for key in ("format", "enum", "minimum", "maximum", "minLength", "maxLength"):
                if key in schema and isinstance(schema[key], (str, int, float, list)):
                    result[key] = schema[key]
        if schema_type == "array" and isinstance(schema.get("items"), Mapping):
            result["items"] = ApiIntegrationEngine._safe_schema(schema["items"])
        if schema_type == "object":
            props = schema.get("properties", {})
            if isinstance(props, Mapping):
                safe_properties: dict[str, Any] = {}
                for name, item in list(props.items())[:100]:
                    if not isinstance(name, str):
                        continue
                    if re.search(r"(secret|token|password|api[_-]?key|authorization|cookie)", name, re.I):
                        raise OpenAPIDiscoveryError(
                            "credential-like schema fields must be bound through a reviewed secret store"
                        )
                    safe_properties[name[:80]] = ApiIntegrationEngine._safe_schema(item)
                result["properties"] = safe_properties
            required = schema.get("required", [])
            if isinstance(required, list):
                result["required"] = [x for x in required[:100] if isinstance(x, str)]
        return result

    @staticmethod
    def _operation_name(operation_id: str, method: str, path: str) -> str:
        source = operation_id or f"api_{method}_{path}"
        clean = re.sub(r"[^a-zA-Z0-9_.-]+", "_", source).strip("_.-").lower()
        if not clean or not clean[0].isalpha():
            clean = "api_" + clean
        clean = clean[:64]
        if not _TOOL_NAME.fullmatch(clean):
            raise OpenAPIDiscoveryError("operationId cannot be converted to a safe tool name")
        return clean

    def preview_and_register(self, document: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(document, Mapping):
            raise OpenAPIDiscoveryError("OpenAPI document must be a JSON object")
        try:
            encoded = json.dumps(document, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            raise OpenAPIDiscoveryError("OpenAPI document must be JSON-compatible") from None
        if len(encoded.encode("utf-8")) > 512 * 1024:
            raise OpenAPIDiscoveryError("OpenAPI document exceeds 512 KiB")
        version = document.get("openapi")
        if not isinstance(version, str) or not (version.startswith("3.0.") or version.startswith("3.1.")):
            raise OpenAPIDiscoveryError("only OpenAPI 3.0.x and 3.1.x are supported")
        paths = document.get("paths")
        if not isinstance(paths, Mapping) or not paths or len(paths) > 100:
            raise OpenAPIDiscoveryError("document must contain 1-100 paths")
        global_security = document.get("security", [])
        if global_security not in (None, []):
            raise OpenAPIDiscoveryError(
                "authenticated OpenAPI operations require a reviewed secret-store adapter; security was not silently ignored"
            )
        servers = self._validate_servers(document.get("servers", []))
        discovered: list[DiscoveredOperation] = []
        names: set[str] = set()
        for path, raw_path_item in paths.items():
            if not isinstance(path, str) or not path.startswith("/") or len(path) > 300:
                raise OpenAPIDiscoveryError("OpenAPI path is invalid")
            path_item = self._resolve_local_refs(raw_path_item, document)
            if not isinstance(path_item, Mapping):
                raise OpenAPIDiscoveryError("path item must be an object")
            self._validate_servers(path_item.get("servers"))
            if path_item.get("security") not in (None, []):
                raise OpenAPIDiscoveryError("path-level security is not supported until secret-store binding exists")
            common_parameters = path_item.get("parameters", [])
            if not isinstance(common_parameters, list):
                raise OpenAPIDiscoveryError("path parameters must be an array")
            for method, raw_operation in path_item.items():
                method = str(method).lower()
                if method not in _METHODS:
                    continue
                operation = self._resolve_local_refs(raw_operation, document)
                if not isinstance(operation, Mapping):
                    raise OpenAPIDiscoveryError("operation must be an object")
                self._validate_servers(operation.get("servers"))
                if operation.get("security") not in (None, []):
                    raise OpenAPIDiscoveryError("operation security requires an explicit secret-store adapter")
                operation_id = operation.get("operationId", "")
                if operation_id and (not isinstance(operation_id, str) or len(operation_id) > 120):
                    raise OpenAPIDiscoveryError("operationId is invalid")
                name = self._operation_name(operation_id, method, path)
                if name in names:
                    raise OpenAPIDiscoveryError("operation names must be unique")
                names.add(name)
                operation_parameters = operation.get("parameters", [])
                if not isinstance(operation_parameters, list):
                    raise OpenAPIDiscoveryError("operation parameters must be an array")
                parameters = list(common_parameters) + list(operation_parameters)
                properties: dict[str, Any] = {}
                parameter_keys: set[str] = set()
                path_parameter_names: set[str] = set()
                required: list[str] = []
                for parameter in parameters:
                    if not isinstance(parameter, Mapping):
                        raise OpenAPIDiscoveryError("parameter must be an object")
                    pname, location = parameter.get("name"), parameter.get("in")
                    if not isinstance(pname, str) or location not in {"path", "query", "header"}:
                        raise OpenAPIDiscoveryError("only path, query, and header parameters are supported")
                    key = f"{location}_{pname}"
                    if key in parameter_keys:
                        raise OpenAPIDiscoveryError("duplicate parameter declarations are not supported")
                    parameter_keys.add(key)
                    if re.search(
                        r"(authorization|cookie|token|api[_-]?key|secret|password)", pname, re.I
                    ):
                        raise OpenAPIDiscoveryError(
                            "credential-like parameters must be bound through a reviewed secret store, not tool arguments"
                        )
                    if location == "path":
                        path_parameter_names.add(pname)
                    properties[key] = self._safe_schema(parameter.get("schema", {}))
                    if location == "path" and parameter.get("required") is not True:
                        raise OpenAPIDiscoveryError("path parameters must be required")
                    if parameter.get("required") is True:
                        required.append(key)
                placeholders = set(re.findall(r"{([^{}]+)}", path))
                remainder = re.sub(r"{[^{}]+}", "", path)
                if "{" in remainder or "}" in remainder:
                    raise OpenAPIDiscoveryError("path template contains malformed braces")
                if placeholders != path_parameter_names:
                    raise OpenAPIDiscoveryError("path template variables must match declared path parameters")
                request_body = operation.get("requestBody")
                if request_body is not None:
                    if not isinstance(request_body, Mapping):
                        raise OpenAPIDiscoveryError("requestBody must be an object")
                    content = request_body.get("content", {})
                    json_content = content.get("application/json") if isinstance(content, Mapping) else None
                    body_schema = json_content.get("schema") if isinstance(json_content, Mapping) else None
                    if body_schema is None:
                        raise OpenAPIDiscoveryError("only application/json request bodies are supported")
                    properties["body"] = self._safe_schema(body_schema)
                    if request_body.get("required") is True:
                        required.append("body")
                description = str(operation.get("summary") or operation.get("description") or
                                  f"{method.upper()} {path}")[:500]
                mutating = method != "get"
                input_schema = {"type": "object", "properties": properties, "required": required}
                discovered.append(DiscoveredOperation(
                    name=name, method=method.upper(), path=path, description=description,
                    permission="read" if not mutating else "propose_change",
                    requires_approval=mutating, idempotent=method in {"get", "put", "delete"},
                    input_schema=input_schema,
                ))
                if len(discovered) > 200:
                    raise OpenAPIDiscoveryError("a document may expose at most 200 operations")
        if not discovered:
            raise OpenAPIDiscoveryError("no supported HTTP operations were found")
        definitions = [
            ToolDefinition(
                name=item.name, description=item.description, input_schema=item.input_schema,
                permission=item.permission, requires_approval=item.requires_approval,
                idempotent=item.idempotent,
            )
            for item in discovered
        ]
        # Preflight every conflict before mutating the registry: discovery is atomic.
        for definition in definitions:
            existing = self.registry.get(definition.name)
            if existing is not None and not self._same_definition(existing.definition, definition):
                raise OpenAPIDiscoveryError(f"tool name conflict: {definition.name}")
        registered: list[str] = []
        for definition in definitions:
            if self.registry.get(definition.name) is None:
                self.registry.register(definition)
            self._api_tool_names.add(definition.name)
            registered.append(definition.name)
        self._persist_registry()
        return {
            "ok": True, "openapi_version": version, "servers": list(servers),
            "operation_count": len(discovered), "registered_tools": registered,
            "executable": False,
            "notice": "تم حفظ عقود الأدوات محلياً؛ لا توجد موصلات HTTP حية أو أسرار محفوظة.",
        }
