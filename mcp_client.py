"""Minimal, fail-closed MCP client transports (stdio and Streamable HTTP).

Only explicit argv/URL endpoints are used. No shell, redirects, automatic tool
registration, or credential discovery. Remote tools are returned as proposals.
"""
from __future__ import annotations

import json
import os
import re
import selectors
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping


class MCPError(RuntimeError):
    pass


def _json_bytes(value: Any, limit: int = 1_000_000) -> bytes:
    try:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        raise MCPError("mcp.invalid_json") from None
    if len(raw) > limit:
        raise MCPError("mcp.message_too_large")
    return raw


def _safe_endpoint(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    ):
        raise MCPError("mcp.insecure_endpoint")
    if not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise MCPError("mcp.invalid_endpoint")
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise MCPError("mcp.redirect_rejected")


class MCPHTTPTransport:
    """One-request/one-response Streamable HTTP subset with session propagation."""

    def __init__(self, endpoint: str, *, bearer_token: str | None = None,
                 token_provider: Any | None = None,
                 timeout: float = 10.0, max_response_bytes: int = 1_000_000):
        self.endpoint = _safe_endpoint(endpoint)
        if bearer_token is not None and (not isinstance(bearer_token, str) or "\r" in bearer_token or "\n" in bearer_token):
            raise MCPError("mcp.invalid_bearer_token")
        if bearer_token is not None and token_provider is not None:
            raise MCPError("mcp.choose_one_auth_source")
        if token_provider is not None and not callable(token_provider):
            raise MCPError("mcp.invalid_token_provider")
        self.bearer_token = bearer_token
        self.token_provider = token_provider
        self.timeout = max(0.2, min(float(timeout), 30.0))
        self.max_response_bytes = max(1024, min(int(max_response_bytes), 4_000_000))
        self.session_id: str | None = None
        self._opener = urllib.request.build_opener(_NoRedirect())

    def request(self, message: Mapping[str, Any]) -> dict[str, Any]:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        token = self.token_provider() if self.token_provider else self.bearer_token
        if token is not None:
            if not isinstance(token, str) or not token.strip() or "\r" in token or "\n" in token:
                raise MCPError("mcp.invalid_bearer_token")
            headers["Authorization"] = "Bearer " + token.strip()
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(self.endpoint, data=_json_bytes(dict(message)),
                                     headers=headers, method="POST")
        try:
            with self._opener.open(req, timeout=self.timeout) as response:
                session = response.headers.get("Mcp-Session-Id")
                if session:
                    self.session_id = session
                content_type = response.headers.get("Content-Type", "").lower()
                raw = response.read(self.max_response_bytes + 1)
            if len(raw) > self.max_response_bytes:
                raise MCPError("mcp.response_too_large")
            if "id" not in message:
                return {}
            if "text/event-stream" in content_type:
                # Accept only a single terminal JSON-RPC data event; multi-event
                # streaming is intentionally left to a dedicated streaming adapter.
                events = [line[5:].strip() for line in raw.decode("utf-8").splitlines()
                          if line.startswith("data:")]
                if not events:
                    raise MCPError("mcp.empty_sse_response")
                payload = json.loads(events[-1])
            else:
                payload = json.loads(raw.decode("utf-8"))
        except MCPError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError):
            raise MCPError("mcp.transport_failed") from None
        if not isinstance(payload, dict):
            raise MCPError("mcp.invalid_response")
        return payload


class MCPStdioTransport:
    """Launch an explicitly configured MCP server without a shell."""

    def __init__(self, argv: list[str], *, env: Mapping[str, str] | None = None,
                 timeout: float = 10.0, max_response_bytes: int = 1_000_000):
        if not isinstance(argv, list) or not argv or any(not isinstance(x, str) or not x for x in argv):
            raise MCPError("mcp.invalid_command")
        self.argv = list(argv)
        self.env = {k: str(v) for k, v in (env or {}).items()
                    if isinstance(k, str) and k.replace("_", "").isalnum()}
        self.timeout = max(0.2, min(float(timeout), 30.0))
        self.max_response_bytes = max(1024, min(int(max_response_bytes), 4_000_000))
        self.process: subprocess.Popen | None = None

    def start(self) -> None:
        if self.process and self.process.poll() is None:
            return
        child_env = {"PATH": os.environ.get("PATH", "")}
        child_env.update(self.env)
        try:
            self.process = subprocess.Popen(
                self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, shell=False, close_fds=True, env=child_env,
                bufsize=0,
            )
        except OSError:
            raise MCPError("mcp.server_start_failed") from None

    def request(self, message: Mapping[str, Any]) -> dict[str, Any]:
        self.start()
        assert self.process and self.process.stdin and self.process.stdout
        try:
            self.process.stdin.write(_json_bytes(dict(message)) + b"\n")
            self.process.stdin.flush()
            if "id" not in message:
                return {}
            selector = selectors.DefaultSelector()
            selector.register(self.process.stdout, selectors.EVENT_READ)
            try:
                ready = selector.select(self.timeout)
                if not ready:
                    raise MCPError("mcp.request_timeout")
                raw = self.process.stdout.readline(self.max_response_bytes + 1)
            finally:
                selector.close()
            if not raw or len(raw) > self.max_response_bytes:
                raise MCPError("mcp.invalid_stdio_response")
            payload = json.loads(raw.decode("utf-8"))
        except MCPError:
            raise
        except (OSError, ValueError, UnicodeError, json.JSONDecodeError):
            raise MCPError("mcp.stdio_failed") from None
        if not isinstance(payload, dict):
            raise MCPError("mcp.invalid_response")
        return payload

    def close(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=1.0)
        self.process = None


class MCPClient:
    def __init__(self, transport: Any, *, client_name: str = "geolink-ai",
                 client_version: str = "0.1.0"):
        if not callable(getattr(transport, "request", None)):
            raise TypeError("transport must expose request")
        self.transport = transport
        self.client_name = client_name
        self.client_version = client_version
        self._next_id = 1
        self.initialized = False
        self._proposed_tools: set[str] = set()
        self._approved_tools: set[str] = set()
        self._tool_proposals: dict[str, dict[str, Any]] = {}

    def _rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        request_id = self._next_id
        self._next_id += 1
        result = self.transport.request({
            "jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}
        })
        if result.get("id") != request_id:
            raise MCPError("mcp.response_id_mismatch")
        if "error" in result:
            raise MCPError("mcp.remote_error")
        value = result.get("result")
        if not isinstance(value, dict):
            raise MCPError("mcp.invalid_result")
        return value

    def initialize(self) -> dict[str, Any]:
        result = self._rpc("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": self.client_name, "version": self.client_version},
        })
        if not isinstance(result.get("protocolVersion"), str):
            raise MCPError("mcp.protocol_negotiation_failed")
        self.transport.request({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.initialized = True
        return result

    def list_tool_proposals(self) -> list[dict[str, Any]]:
        if not self.initialized:
            self.initialize()
        result = self._rpc("tools/list")
        tools = result.get("tools")
        if not isinstance(tools, list) or len(tools) > 500:
            raise MCPError("mcp.invalid_tool_list")
        proposals = []
        self._proposed_tools = set()
        self._approved_tools.clear()
        self._tool_proposals = {}
        for item in tools:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                continue
            schema = item.get("inputSchema", {"type": "object", "properties": {}})
            if not isinstance(schema, dict) or schema.get("type") != "object":
                continue
            self._proposed_tools.add(item["name"])
            proposal = {
                "name": item["name"], "description": str(item.get("description", ""))[:2000],
                "input_schema": schema, "status": "quarantined_review_required",
            }
            self._tool_proposals[item["name"]] = proposal
            proposals.append(proposal)
        return proposals

    def approve_tool(self, name: str) -> None:
        """Explicitly approve a tool discovered from this server's latest list."""
        if not isinstance(name, str) or name not in self._proposed_tools:
            raise MCPError("mcp.tool_not_proposed")
        self._approved_tools.add(name)

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.initialized:
            self.initialize()
        if not isinstance(name, str) or not name or not isinstance(arguments, dict):
            raise MCPError("mcp.invalid_tool_call")
        if name not in self._approved_tools:
            raise MCPError("mcp.tool_not_approved")
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError") is True:
            raise MCPError("mcp.tool_execution_failed")
        return result

    def close(self) -> None:
        close = getattr(self.transport, "close", None)
        if callable(close):
            close()


class MCPToolBridge:
    """Expose explicitly approved remote MCP tools through the local governed registry."""

    def __init__(self, client: MCPClient, registry: Any, *, server_id: str):
        from tool_runtime import ToolRegistry
        if not isinstance(client, MCPClient) or not isinstance(registry, ToolRegistry):
            raise TypeError("MCPToolBridge requires MCPClient and ToolRegistry")
        if not isinstance(server_id, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{1,23}", server_id):
            raise ValueError("server_id must be a short lowercase slug")
        self.client = client
        self.registry = registry
        self.server_id = server_id

    def register_approved_tool(self, remote_name: str) -> str:
        from tool_runtime import ToolDefinition
        if remote_name not in self.client._approved_tools:
            raise MCPError("mcp.tool_not_approved")
        proposal = self.client._tool_proposals.get(remote_name)
        if not isinstance(proposal, dict):
            raise MCPError("mcp.tool_not_proposed")
        safe_name = re.sub(r"[^a-z0-9_.-]+", "-", remote_name.lower()).strip("-.")
        digest = __import__("hashlib").sha256(remote_name.encode("utf-8")).hexdigest()[:8]
        local_name = f"mcp.{self.server_id}.{safe_name}"
        if len(local_name) > 64:
            local_name = f"mcp.{self.server_id}.{safe_name[:40]}.{digest}"
        schema = proposal["input_schema"]
        definition = ToolDefinition(
            name=local_name,
            description=f"MCP {self.server_id} remote tool {remote_name}: {proposal['description'] or 'Reviewed remote tool'}",
            input_schema=schema,
            permission="execute_safe",
            requires_approval=True,
            idempotent=False,
        )

        def handler(**arguments: Any) -> dict[str, Any]:
            return self.client.call_tool(remote_name, arguments)

        try:
            self.registry.register(definition, handler=handler)
        except (TypeError, ValueError):
            raise MCPError("mcp.local_tool_registration_failed") from None
        return local_name
