"""Pinned, allowlisted HTTPS execution for separately reviewed API operations.

OpenAPI discovery remains declarative. This executor accepts only a deployment-
reviewed operation object and must be called from the governed tool runtime.
Credentials and approval decisions are supplied by trusted server-side resolvers.
"""
from __future__ import annotations

from dataclasses import dataclass
import http.client
import ipaddress
import json
import re
import socket
import ssl
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote, urlencode, urlsplit


class ApiExecutionDenied(PermissionError):
    """The operation failed a security or governance gate."""


class ApiExecutionError(RuntimeError):
    """The remote API request failed safely."""


@dataclass(frozen=True)
class ApprovedApiOperation:
    operation_id: str
    base_url: str
    method: str
    path_template: str
    allowed_hosts: tuple[str, ...]
    path_parameters: tuple[str, ...] = ()
    query_parameters: tuple[str, ...] = ()
    header_parameters: tuple[str, ...] = ()
    body_allowed: bool = False
    requires_approval: bool = True
    idempotent: bool = False
    secret_ref: str | None = None
    credential_header: str | None = None


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection pinned to a prevalidated address while retaining TLS hostname checks."""
    def __init__(self, host: str, port: int, address: str, timeout: float, context: ssl.SSLContext):
        super().__init__(host, port, timeout=timeout, context=context)
        self._pinned_address = address

    def connect(self) -> None:
        raw = socket.create_connection((self._pinned_address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


class SafeApiExecutor:
    METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
    SAFE_HEADER_NAMES = frozenset({"accept", "if-match", "if-none-match", "x-request-id"})
    CREDENTIAL_HEADERS = frozenset({"authorization", "x-api-key"})

    def __init__(
        self,
        *,
        credential_resolver: Callable[[str], str] | None,
        authorization_check: Callable[[ApprovedApiOperation, str, str], bool],
        approval_verifier: Callable[[str, Mapping[str, Any], str, str], bool],
        dns_resolver: Callable[[str, int], Sequence[str]] | None = None,
        transport: Callable[..., Mapping[str, Any]] | None = None,
        timeout: float = 15.0,
        max_response_bytes: int = 256 * 1024,
        require_governed_context: bool = True,
    ) -> None:
        if not callable(authorization_check) or not callable(approval_verifier):
            raise TypeError("trusted authorization and approval verifiers are required")
        if credential_resolver is not None and not callable(credential_resolver):
            raise TypeError("credential_resolver must be callable")
        self.credential_resolver = credential_resolver
        self.authorization_check = authorization_check
        self.approval_verifier = approval_verifier
        self.dns_resolver = dns_resolver or self._resolve_dns
        self.transport = transport or self._https_transport
        if not callable(self.dns_resolver) or not callable(self.transport):
            raise TypeError("DNS resolver and transport must be callable")
        self.timeout = max(2.0, min(float(timeout), 30.0))
        self.max_response_bytes = max(1024, min(int(max_response_bytes), 1024 * 1024))
        if not isinstance(require_governed_context, bool):
            raise TypeError("require_governed_context must be boolean")
        self.require_governed_context = require_governed_context

    @staticmethod
    def _resolve_dns(host: str, port: int) -> tuple[str, ...]:
        try:
            rows = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError:
            raise ApiExecutionDenied("API host DNS resolution failed") from None
        return tuple(dict.fromkeys(row[4][0] for row in rows))

    @staticmethod
    def _normalize_host(host: str) -> str:
        if not isinstance(host, str) or not host or not host.isascii():
            raise ApiExecutionDenied("API hostname is invalid")
        normalized = host.lower().rstrip(".")
        if not normalized or any(ch in normalized for ch in "/\\@%"):
            raise ApiExecutionDenied("API hostname is invalid")
        return normalized

    def _validate_operation(self, operation: ApprovedApiOperation) -> tuple[Any, str, int, str]:
        if not isinstance(operation, ApprovedApiOperation):
            raise TypeError("operation must be deployment-reviewed ApprovedApiOperation")
        if not isinstance(operation.body_allowed, bool):
            raise ApiExecutionDenied("API body policy is invalid")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}", operation.operation_id):
            raise ApiExecutionDenied("operation identity is invalid")
        method = operation.method.upper() if isinstance(operation.method, str) else ""
        if method not in self.METHODS:
            raise ApiExecutionDenied("HTTP method is not permitted")
        parsed = urlsplit(operation.base_url)
        host = self._normalize_host(parsed.hostname or "")
        try:
            ipaddress.ip_address(host)
            raise ApiExecutionDenied("API base URL must use a reviewed DNS hostname")
        except ValueError:
            pass
        try:
            port = parsed.port or 443
        except ValueError:
            raise ApiExecutionDenied("API port is invalid") from None
        if (parsed.scheme != "https" or parsed.username or parsed.password
                or parsed.query or parsed.fragment or port != 443):
            raise ApiExecutionDenied("API base URL must be HTTPS on port 443 without credentials or query")
        if "%" in parsed.path or re.search(r"(^|/)\\.\\.?(/|$)", parsed.path):
            raise ApiExecutionDenied("API base URL path contains encoded or dot segments")
        if not isinstance(operation.allowed_hosts, (tuple, list)) or not operation.allowed_hosts:
            raise ApiExecutionDenied("API hostname allowlist is empty or invalid")
        allowlist = {self._normalize_host(x) for x in operation.allowed_hosts}
        if host not in allowlist:
            raise ApiExecutionDenied("API hostname is not in the reviewed allowlist")
        if isinstance(operation.path_template, str) and "%" in operation.path_template:
            raise ApiExecutionDenied("encoded characters are not allowed in API path templates")
        if (not isinstance(operation.path_template, str) or not operation.path_template.startswith("/")
                or operation.path_template.startswith("//") or "?" in operation.path_template
                or "#" in operation.path_template or "\\" in operation.path_template):
            raise ApiExecutionDenied("API path template is invalid")
        if re.search(r"(^|/)\.\.?(/|$)", operation.path_template):
            raise ApiExecutionDenied("API path traversal is not permitted")
        for group in (operation.path_parameters, operation.query_parameters, operation.header_parameters):
            if len(set(group)) != len(group) or any(not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", x) for x in group):
                raise ApiExecutionDenied("API parameter declaration is invalid")
        for header in operation.header_parameters:
            if header.lower() not in self.SAFE_HEADER_NAMES:
                raise ApiExecutionDenied("API header parameter is not allowlisted")
        if operation.secret_ref:
            if (not isinstance(operation.secret_ref, str)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}", operation.secret_ref)
                    or not operation.credential_header
                    or operation.credential_header.lower() not in self.CREDENTIAL_HEADERS):
                raise ApiExecutionDenied("credential binding is invalid")
        elif operation.credential_header:
            raise ApiExecutionDenied("credential header requires a secret reference")
        if not isinstance(operation.requires_approval, bool) or not isinstance(operation.idempotent, bool):
            raise ApiExecutionDenied("operation governance flags are invalid")
        base_path = parsed.path.rstrip("/")
        if re.search(r"(^|/)\.\.?(/|$)", base_path):
            raise ApiExecutionDenied("API base path traversal is not permitted")
        if method != "GET" and not operation.requires_approval:
            raise ApiExecutionDenied("mutating API operations must require durable approval")
        return parsed, host, port, base_path

    def _public_addresses(self, host: str, port: int) -> tuple[str, ...]:
        try:
            addresses = tuple(dict.fromkeys(self.dns_resolver(host, port)))
        except ApiExecutionDenied:
            raise
        except Exception:
            raise ApiExecutionDenied("API host resolution failed") from None
        if not addresses or len(addresses) > 16:
            raise ApiExecutionDenied("API host resolved to an invalid number of addresses")
        for raw in addresses:
            try:
                address = ipaddress.ip_address(raw)
            except ValueError:
                raise ApiExecutionDenied("API host returned an invalid IP address") from None
            if not address.is_global:
                raise ApiExecutionDenied("API host resolves to a non-public address")
        return addresses

    @staticmethod
    def _encode_scalar(value: Any) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (str, int, float)):
            if isinstance(value, float) and (value != value or abs(value) == float("inf")):
                raise ApiExecutionDenied("API parameter is not finite")
            return str(value)
        raise ApiExecutionDenied("API parameter must be a scalar")

    def execute(
        self,
        operation: ApprovedApiOperation,
        arguments: Mapping[str, Any],
        *,
        actor_role: str | None = None,
        actor_id: str | None = None,
        approval_id: str | None = None,
        governed_context: Any | None = None,
    ) -> dict[str, Any]:
        if self.require_governed_context:
            from tool_runtime import GovernedToolContext
            if (not isinstance(governed_context, GovernedToolContext)
                    or not governed_context.is_runtime_issued()
                    or governed_context.tool_name != operation.operation_id):
                raise ApiExecutionDenied("valid governed tool context is required")
            actor_role = governed_context.actor_role
            actor_id = governed_context.actor_id
            approval_id = governed_context.approval_request_id
        elif governed_context is not None:
            from tool_runtime import GovernedToolContext
            if (not isinstance(governed_context, GovernedToolContext)
                    or not governed_context.is_runtime_issued()
                    or governed_context.tool_name != operation.operation_id):
                raise ApiExecutionDenied("valid governed tool context is required")
            actor_role = governed_context.actor_role
            actor_id = governed_context.actor_id
            approval_id = governed_context.approval_request_id
        parsed, host, port, base_path = self._validate_operation(operation)
        if not isinstance(arguments, Mapping):
            raise ApiExecutionDenied("API arguments must be an object")
        try:
            encoded_arguments = json.dumps(dict(arguments), ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            raise ApiExecutionDenied("API arguments must be finite JSON") from None
        if len(encoded_arguments) > 64 * 1024:
            raise ApiExecutionDenied("API arguments exceed the safety limit")
        if not isinstance(actor_role, str) or not actor_role.strip() or not isinstance(actor_id, str) or not actor_id.strip():
            raise ApiExecutionDenied("trusted actor identity is required")
        if self.authorization_check(operation, actor_role, actor_id) is not True:
            raise ApiExecutionDenied("API operation authorization was denied")
        if operation.requires_approval:
            if governed_context is not None:
                if not governed_context.approval_consumed or not approval_id:
                    raise ApiExecutionDenied("ToolExecutionEngine has not consumed a durable approval")
            else:
                if not isinstance(approval_id, str) or not approval_id.strip():
                    raise ApiExecutionDenied("a durable approval is required")
                if self.approval_verifier(operation.operation_id, arguments, approval_id, actor_id) is not True:
                    raise ApiExecutionDenied("durable approval verification failed")

        allowed_keys = ({f"path_{x}" for x in operation.path_parameters}
                        | {f"query_{x}" for x in operation.query_parameters}
                        | {f"header_{x}" for x in operation.header_parameters}
                        | ({"body"} if operation.body_allowed else set()))
        if set(arguments) != allowed_keys.intersection(arguments) or set(arguments) - allowed_keys:
            raise ApiExecutionDenied("API arguments contain undeclared fields")
        for name in operation.path_parameters:
            if f"path_{name}" not in arguments:
                raise ApiExecutionDenied("required API path parameter is missing")
        path = operation.path_template
        placeholders = set(re.findall(r"{([^{}]+)}", path))
        if placeholders != set(operation.path_parameters):
            raise ApiExecutionDenied("path placeholders must match reviewed path parameters")
        for name in operation.path_parameters:
            value = self._encode_scalar(arguments[f"path_{name}"])
            if any(ch in value for ch in ("/", "\\", "%")) or value in {".", ".."}:
                raise ApiExecutionDenied("API path parameter contains a traversal or encoded-separator value")
            path = path.replace("{" + name + "}", quote(value, safe=""))
        if "{" in path or "}" in path:
            raise ApiExecutionDenied("API path contains an unresolved parameter")
        query = []
        for name in operation.query_parameters:
            key = f"query_{name}"
            if key in arguments:
                raw = arguments[key]
                values = raw if isinstance(raw, list) else [raw]
                query.extend((name, self._encode_scalar(value)) for value in values)
        target = base_path + path
        if query:
            target += "?" + urlencode(query)
        headers: dict[str, str] = {"Accept": "application/json"}
        for name in operation.header_parameters:
            key = f"header_{name}"
            if key in arguments:
                value = arguments[key]
                if not isinstance(value, str) or "\r" in value or "\n" in value or len(value) > 1024:
                    raise ApiExecutionDenied("API header value is invalid")
                headers["-".join(part.capitalize() for part in name.split("-"))] = value
        if operation.secret_ref:
            if self.credential_resolver is None:
                raise ApiExecutionDenied("secret store is unavailable")
            secret = self.credential_resolver(operation.secret_ref)
            if not isinstance(secret, str) or not secret or len(secret) > 8192 or "\r" in secret or "\n" in secret:
                raise ApiExecutionDenied("secret store returned an invalid credential")
            headers[operation.credential_header] = secret
        body = None
        if "body" in arguments:
            if operation.method.upper() not in {"POST", "PUT", "PATCH"}:
                raise ApiExecutionDenied("request body is not permitted for this method")
            try:
                body = json.dumps(arguments["body"], ensure_ascii=False, allow_nan=False).encode("utf-8")
            except (TypeError, ValueError):
                raise ApiExecutionDenied("API request body must be finite JSON") from None
            if len(body) > 128 * 1024:
                raise ApiExecutionDenied("API request body exceeds the safety limit")
            headers["Content-Type"] = "application/json"
        addresses = self._public_addresses(host, port)
        url = f"https://{host}{base_path}{target[len(base_path):]}"
        try:
            response = self.transport(url=url, method=operation.method.upper(), headers=headers,
                body=body, timeout=self.timeout, max_bytes=self.max_response_bytes, addresses=addresses)
        except ApiExecutionDenied:
            raise
        except Exception:
            raise ApiExecutionError("API request failed; response details were withheld") from None
        if not isinstance(response, Mapping) or type(response.get("status")) is not int:
            raise ApiExecutionError("API transport returned an invalid response")
        status = response["status"]
        if 300 <= status < 400:
            raise ApiExecutionDenied("API redirects are disabled")
        response_body = response.get("body", b"")
        if isinstance(response_body, bytes):
            if len(response_body) > self.max_response_bytes:
                raise ApiExecutionError("API response exceeds the configured size limit")
            raw = response_body
            try:
                decoded = raw.decode("utf-8")
                result: Any = json.loads(decoded) if decoded else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                result = {"text": raw[:4096].decode("utf-8", errors="replace")}
        elif isinstance(response_body, (dict, list)):
            result = response_body
            if len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")) > self.max_response_bytes:
                raise ApiExecutionError("API response exceeds the configured size limit")
        else:
            raise ApiExecutionError("API response body has an unsupported type")
        if status < 200 or status >= 300:
            raise ApiExecutionError(f"API returned HTTP {status}")
        return {"ok": True, "status": "completed", "http_status": status, "result": result}

    @staticmethod
    def _https_transport(*, url: str, method: str, headers: Mapping[str, str],
                         body: bytes | None, timeout: float, max_bytes: int,
                         addresses: Sequence[str]) -> dict[str, Any]:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        port = parsed.port or 443
        if not addresses:
            raise ApiExecutionDenied("no validated API address is available")
        context = ssl.create_default_context()
        connection = _PinnedHTTPSConnection(host, port, addresses[0], timeout, context)
        try:
            connection.request(method, parsed.path + (("?" + parsed.query) if parsed.query else ""),
                               body=body, headers=dict(headers))
            response = connection.getresponse()
            if 300 <= response.status < 400:
                return {"status": response.status, "body": b""}
            raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise ApiExecutionError("API response exceeds the configured size limit")
            return {"status": response.status, "body": raw}
        finally:
            connection.close()


def attach_reviewed_api_handler(registry: Any, executor: SafeApiExecutor,
                                operation: ApprovedApiOperation) -> None:
    """Attach an API executor only to an existing declarative tool contract."""
    from tool_runtime import ToolRegistry
    if not isinstance(registry, ToolRegistry) or not isinstance(executor, SafeApiExecutor):
        raise TypeError("reviewed ToolRegistry and SafeApiExecutor are required")
    existing = registry.get(operation.operation_id)
    if existing is None:
        raise ApiExecutionDenied("discover and review the API contract before attaching an executor")
    definition = existing.definition
    expected_permission = "read" if operation.method.upper() == "GET" else "propose_change"
    if (definition.permission != expected_permission
            or definition.requires_approval != operation.requires_approval
            or definition.idempotent != operation.idempotent):
        raise ApiExecutionDenied("reviewed API executor does not match the registered tool governance contract")
    if existing.handler is not None:
        raise ApiExecutionDenied("API tool already has a live handler")

    def handler(**arguments: Any) -> dict[str, Any]:
        context = arguments.pop("_geolink_context", None)
        return executor.execute(operation, arguments, governed_context=context)

    handler.__name__ = operation.operation_id
    handler.__geolink_context_aware__ = True
    registry.attach_handler(operation.operation_id, handler)
