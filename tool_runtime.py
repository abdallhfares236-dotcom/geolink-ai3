"""Governed tool registry and execution primitives for GeoLink AI.

Registration is declarative: handlers are never invoked by registration.
The default execution mode is mock. This module does not sandbox Python handlers;
live handlers must be trusted, reviewed functions with their own resource limits.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
import hashlib
import json
import re
import time
from typing import Any, Callable, Dict, List, Mapping, Optional


_PERMISSION_BY_ROLE = {
    "general": {"read", "plan", "execute_safe", "propose_change"},
    "researcher": {"read", "plan", "execute_safe"},
    "coder": {"read", "plan", "execute_safe", "propose_change", "run_sandbox"},
    "ui_builder": {"read", "plan", "execute_safe", "propose_change"},
    "tester": {"read", "plan", "execute_safe", "verify", "run_sandbox"},
    "admin": {"read", "plan", "execute_safe", "verify", "run_sandbox",
              "propose_change", "approve_sensitive"},
}
_SECRET_KEY = re.compile(r"(secret|token|password|api[_-]?key|authorization|cookie)", re.I)
_NAME = re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")
_MAX_INPUT_BYTES = 64 * 1024
_MAX_RESULT_BYTES = 64 * 1024


def _freeze_schema(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze_schema(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_schema(item) for item in value)
    return value


def _thaw_schema(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_schema(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw_schema(item) for item in value]
    return value


_GOVERNED_CONTEXT_TOKEN = object()


@dataclass(frozen=True)
class GovernedToolContext:
    """Runtime-issued proof that a tool handler passed the governed execution path."""
    tool_name: str
    actor_role: str
    actor_id: str | None
    approval_request_id: str | None
    approval_consumed: bool
    _issuer: Any = field(repr=False, compare=False)

    @classmethod
    def _issue(cls, *, tool_name: str, actor_role: str, actor_id: str | None,
               approval_request_id: str | None, approval_consumed: bool) -> "GovernedToolContext":
        return cls(tool_name, actor_role, actor_id, approval_request_id,
                   approval_consumed, _GOVERNED_CONTEXT_TOKEN)

    def is_runtime_issued(self) -> bool:
        return self._issuer is _GOVERNED_CONTEXT_TOKEN


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    input_schema: Mapping[str, Any]
    permission: str = "execute_safe"
    requires_approval: bool = False
    idempotent: bool = False


@dataclass(frozen=True)
class RegisteredTool:
    definition: ToolDefinition
    handler: Optional[Callable[..., Any]] = None


class ToolRegistry:
    """Stores reviewed tool definitions and optional trusted handlers."""

    def __init__(self) -> None:
        self._tools: Dict[str, RegisteredTool] = {}

    def register(
        self,
        definition: ToolDefinition,
        handler: Optional[Callable[..., Any]] = None,
    ) -> None:
        if not isinstance(definition, ToolDefinition):
            raise TypeError("definition must be a ToolDefinition")
        if not _NAME.fullmatch(definition.name):
            raise ValueError("invalid tool name")
        if definition.name in self._tools:
            raise ValueError("tool already registered")
        if not isinstance(definition.description, str) or not definition.description.strip():
            raise ValueError("tool description is required")
        if not isinstance(definition.requires_approval, bool) or not isinstance(definition.idempotent, bool):
            raise ValueError("tool approval and idempotency flags must be booleans")
        if handler is not None and not callable(handler):
            raise TypeError("handler must be callable")
        if definition.permission not in {
            "read", "plan", "execute_safe", "verify", "run_sandbox",
            "propose_change", "approve_sensitive",
        }:
            raise ValueError("unknown permission")
        schema = definition.input_schema
        if not isinstance(schema, Mapping) or schema.get("type") != "object":
            raise ValueError("input_schema must be an object schema")
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, Mapping):
            raise ValueError("schema properties must be an object")
        if not isinstance(required, list) or any(not isinstance(key, str) for key in required):
            raise ValueError("schema required must be a list of names")
        if any(key not in properties for key in required):
            raise ValueError("required fields must exist in properties")
        if not isinstance(schema.get("additionalProperties", False), bool):
            raise ValueError("additionalProperties must be a boolean")
        supported_types = {"string", "integer", "number", "boolean", "object", "array", "null"}
        try:
            schema_bytes = json.dumps(schema, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            raise ValueError("input_schema must contain only finite JSON-compatible values") from None
        if len(schema_bytes) > _MAX_INPUT_BYTES:
            raise ValueError("input_schema exceeds configured size limit")
        for key, rule in properties.items():
            if not isinstance(key, str) or not isinstance(rule, Mapping):
                raise ValueError("each property must have an object rule")
            expected = rule.get("type")
            if expected is not None and expected not in supported_types:
                raise ValueError("unsupported property type")
            if "maxLength" in rule and (
                not isinstance(rule["maxLength"], int) or isinstance(rule["maxLength"], bool)
                or rule["maxLength"] < 0
            ):
                raise ValueError("maxLength must be a non-negative integer")
            if "enum" in rule and not isinstance(rule["enum"], list):
                raise ValueError("enum must be a list")
        frozen_definition = ToolDefinition(
            name=definition.name,
            description=definition.description,
            input_schema=_freeze_schema(schema),
            permission=definition.permission,
            requires_approval=definition.requires_approval,
            idempotent=definition.idempotent,
        )
        self._tools[definition.name] = RegisteredTool(frozen_definition, handler)

    def attach_handler(self, name: str, handler: Callable[..., Any]) -> None:
        """Attach a reviewed handler to an existing declarative contract exactly once."""
        if not isinstance(name, str) or not callable(handler):
            raise TypeError("tool name and callable handler are required")
        existing = self._tools.get(name)
        if existing is None:
            raise KeyError("tool contract is not registered")
        if existing.handler is not None:
            raise ValueError("tool already has a handler")
        self._tools[name] = RegisteredTool(existing.definition, handler)

    def get(self, name: str) -> Optional[RegisteredTool]:
        return self._tools.get(name)

    def list_tools(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": item.definition.name,
                "description": item.definition.description,
                "permission": item.definition.permission,
                "requires_approval": item.definition.requires_approval,
                "idempotent": item.definition.idempotent,
                "input_schema": _thaw_schema(item.definition.input_schema),
                "has_handler": item.handler is not None,
            }
            for item in self._tools.values()
        ]


class ToolRouter:
    """Resolves only explicitly registered tool names."""

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry

    def resolve(self, tool_name: str) -> RegisteredTool:
        item = self.registry.get(tool_name)
        if item is None:
            raise KeyError("tool is not registered")
        return item


class ToolExecutionEngine:
    """Mock-first executor with RBAC, approval gates, limits and audit events."""

    def __init__(
        self,
        registry: ToolRegistry,
        mode: str = "mock",
        max_input_bytes: int = _MAX_INPUT_BYTES,
        max_runtime_sec: float = 30.0,
        audit_store: Any | None = None,
        approval_store: Any | None = None,
        idempotency_store: Any | None = None,
    ) -> None:
        if mode not in {"mock", "live"}:
            raise ValueError("mode must be 'mock' or 'live'")
        self.router = ToolRouter(registry)
        self.mode = mode
        self.max_input_bytes = max(1, min(int(max_input_bytes), _MAX_INPUT_BYTES))
        self.max_runtime_sec = max(0.1, min(float(max_runtime_sec), 300.0))
        if audit_store is not None and not callable(getattr(audit_store, "record", None)):
            raise TypeError("audit_store must expose a callable record method")
        self.audit_store = audit_store
        if approval_store is not None and not all(
            callable(getattr(approval_store, method, None))
            for method in ("create_request", "consume")
        ):
            raise TypeError("approval_store must expose create_request and consume methods")
        self.approval_store = approval_store
        if idempotency_store is not None and not all(
            callable(getattr(idempotency_store, method, None))
            for method in ("reserve", "complete", "fail", "release")
        ):
            raise TypeError("idempotency_store must expose reserve, complete, fail and release")
        self.idempotency_store = idempotency_store
        self._idempotency: Dict[str, Dict[str, Any]] = {}
        self._audit: List[Dict[str, Any]] = []

    @staticmethod
    def _has_permission(role: str, permission: str) -> bool:
        # Unknown roles fail closed; they never inherit the general role.
        return role in _PERMISSION_BY_ROLE and permission in _PERMISSION_BY_ROLE[role]

    @staticmethod
    def _matches_type(value: Any, expected: str) -> bool:
        checks = {
            "string": lambda v: isinstance(v, str),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "boolean": lambda v: isinstance(v, bool),
            "object": lambda v: isinstance(v, dict),
            "array": lambda v: isinstance(v, list),
            "null": lambda v: v is None,
        }
        return checks.get(expected, lambda _v: False)(value)

    def _validate_args(self, schema: Mapping[str, Any], args: Any) -> Optional[str]:
        if not isinstance(args, dict):
            return "arguments must be an object"
        try:
            encoded = json.dumps(args, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            return "arguments must be JSON-compatible"
        if len(encoded) > self.max_input_bytes:
            return "input exceeds configured size limit"

        properties = schema.get("properties", {})
        required = schema.get("required", [])
        for key in required:
            if key not in args:
                return "missing required argument"
        if schema.get("additionalProperties", False) is False:
            if any(key not in properties for key in args):
                return "unknown argument"
        for key, value in args.items():
            rule = properties.get(key)
            if rule is None:
                continue
            expected = rule.get("type") if isinstance(rule, Mapping) else None
            if expected and not self._matches_type(value, expected):
                return "argument type mismatch"
            if isinstance(value, str):
                if len(value) > int(rule.get("maxLength", self.max_input_bytes)):
                    return "string argument exceeds length limit"
                if "enum" in rule and value not in rule["enum"]:
                    return "argument value is not allowed"
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if "minimum" in rule and value < rule["minimum"]:
                    return "argument is below minimum"
                if "maximum" in rule and value > rule["maximum"]:
                    return "argument exceeds maximum"
        return None

    @staticmethod
    def _redact(value: Any, depth: int = 0) -> Any:
        if depth > 5:
            return "[depth-limited]"
        if isinstance(value, dict):
            return {
                str(key): ("[REDACTED]" if _SECRET_KEY.search(str(key))
                           else ToolExecutionEngine._redact(item, depth + 1))
                for key, item in list(value.items())[:50]
            }
        if isinstance(value, list):
            return [ToolExecutionEngine._redact(item, depth + 1) for item in value[:50]]
        if isinstance(value, str):
            return value[:500]
        if value is None or isinstance(value, (bool, int, float)):
            return value
        return "[unsupported]"

    def _record(self, actor: str, tool: str, status: str, details: Dict[str, Any]) -> bool:
        event = {
            "timestamp": time.time(),
            "actor_role": actor,
            "tool": tool,
            "status": status,
            "details": self._redact(details),
        }
        self._audit.append(event)
        self._audit = self._audit[-2000:]
        if self.audit_store is not None:
            try:
                self.audit_store.record(event)
            except Exception:
                return False
        return True

    def request_approval(
        self, tool_name: str, arguments: Optional[Dict[str, Any]] = None,
        actor_role: str = "general", requested_by: str = "", ttl_seconds: int = 900,
    ) -> Dict[str, Any]:
        if self.approval_store is None:
            return {"ok": False, "status": "approval_unavailable"}
        if not isinstance(actor_role, str) or not isinstance(requested_by, str):
            return {"ok": False, "status": "invalid"}
        try:
            registered = self.router.resolve(tool_name)
        except KeyError:
            return {"ok": False, "status": "denied", "error": "الأداة غير مسجلة."}
        definition = registered.definition
        args = arguments if arguments is not None else {}
        if not definition.requires_approval:
            return {"ok": False, "status": "not_required"}
        validation_error = self._validate_args(definition.input_schema, args)
        if validation_error:
            return {"ok": False, "status": "invalid", "error": validation_error}
        if not self._has_permission(actor_role, definition.permission):
            return {"ok": False, "status": "denied"}
        from approval_store import ApprovalStore
        if not callable(getattr(self.approval_store, "get_or_create_pending_request", None)):
            return {"ok": False, "status": "approval_store_contract_unsupported"}
        try:
            request = self.approval_store.get_or_create_pending_request(
                tool_name=tool_name, actor_role=actor_role, requested_by=requested_by,
                arguments=args, definition=ApprovalStore.definition_payload(definition),
                ttl_seconds=ttl_seconds,
            )
        except (TypeError, ValueError):
            return {"ok": False, "status": "invalid"}
        except Exception:
            return {"ok": False, "status": "approval_unavailable"}
        return {"ok": True, **request}

    def execute(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        actor_role: str = "general",
        approved: bool = False,
        idempotency_key: Optional[str] = None,
        approval_request_id: Optional[str] = None,
        actor_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not isinstance(tool_name, str) or not isinstance(actor_role, str):
            return {"ok": False, "status": "denied", "error": "هوية الأداة أو الدور غير صالحة."}
        if not isinstance(approved, bool):
            return {"ok": False, "status": "invalid", "error": "قيمة الموافقة يجب أن تكون منطقية صريحة."}
        args = arguments if arguments is not None else {}
        if not isinstance(args, dict) or "_geolink_context" in args:
            return {"ok": False, "status": "invalid",
                    "error": "reserved execution context cannot be supplied as tool arguments."}
        try:
            registered = self.router.resolve(tool_name)
        except KeyError:
            self._record(actor_role, tool_name, "denied", {"reason": "not_registered"})
            return {"ok": False, "status": "denied", "error": "الأداة غير مسجلة."}

        definition = registered.definition
        validation_error = self._validate_args(definition.input_schema, args)
        if validation_error:
            self._record(actor_role, tool_name, "invalid", {"reason": validation_error})
            return {"ok": False, "status": "invalid", "error": validation_error}

        if not self._has_permission(actor_role, definition.permission):
            self._record(actor_role, tool_name, "denied", {"reason": "permission"})
            return {"ok": False, "status": "denied", "error": "لا يملك الدور صلاحية هذه الأداة."}

        # The legacy boolean is deliberately not an authorization credential.
        # Mock mode has no external effect; live mode requires a durable,
        # exact-binding, single-use approval record.
        if definition.requires_approval and self.mode == "live":
            if self.approval_store is None:
                return {"ok": False, "status": "approval_unavailable",
                        "error": "مخزن الموافقات غير مهيأ؛ رُفض التنفيذ."}
            if not actor_id:
                self._record(actor_role, tool_name, "approval_required", {"reason": "trusted_actor_missing"})
                return {"ok": False, "status": "approval_identity_required",
                        "error": "يلزم معرف منفذ موثوق لإنشاء أو استهلاك الموافقة."}
            if not approval_request_id:
                if not all(callable(getattr(self.approval_store, method, None))
                           for method in ("get_or_create_pending_request", "find_approved_request")):
                    return {"ok": False, "status": "approval_store_contract_unsupported",
                            "error": "مخزن الموافقات لا يدعم إنشاء الطلبات والبحث الدقيق؛ رُفض التنفيذ."}
                from approval_store import ApprovalStore
                binding = {
                    "tool_name": tool_name,
                    "actor_role": actor_role,
                    "actor_id": actor_id,
                    "arguments": args,
                    "definition": ApprovalStore.definition_payload(definition),
                }
                try:
                    approved_id = self.approval_store.find_approved_request(**binding)
                    if approved_id:
                        approval_request_id = approved_id
                    else:
                        pending = self.approval_store.get_or_create_pending_request(
                            tool_name=tool_name, actor_role=actor_role,
                            requested_by=actor_id, arguments=args,
                            definition=binding["definition"],
                        )
                        self._record(actor_role, tool_name, "approval_pending", {
                            "request_id": pending["request_id"],
                            "created": pending.get("created", False),
                        })
                        return {
                            "ok": False, "status": "approval_pending",
                            "approval_request_id": pending["request_id"],
                            "created": pending.get("created", False),
                            "error": "تم حفظ طلب الموافقة؛ لا يحدث أي أثر خارجي قبل الاعتماد.",
                        }
                except Exception:
                    self._record(actor_role, tool_name, "approval_unavailable", {"reason": "request_persistence_failed"})
                    return {"ok": False, "status": "approval_unavailable",
                            "error": "تعذر إنشاء طلب موافقة دائم؛ رُفض التنفيذ."}

        if self.mode == "live" and registered.handler is None:
            self._record(actor_role, tool_name, "unavailable", {"reason": "no_handler"})
            return {"ok": False, "status": "unavailable", "error": "لا يوجد منفذ موثوق مسجل لهذه الأداة."}

        key = None
        durable_reserved = False
        if idempotency_key is not None:
            if not isinstance(idempotency_key, str) or not (1 <= len(idempotency_key) <= 128):
                return {"ok": False, "status": "invalid", "error": "مفتاح idempotency غير صالح."}
            if not definition.idempotent:
                return {"ok": False, "status": "invalid", "error": "الأداة لا تعلن دعم idempotency."}
            key = hashlib.sha256(f"{tool_name}:{idempotency_key}".encode()).hexdigest()
            if self.idempotency_store is not None and self.mode == "live":
                if not isinstance(actor_id, str) or not actor_id.strip():
                    return {"ok": False, "status": "idempotency_identity_required",
                            "error": "يلزم معرف منفذ موثوق لاستخدام idempotency المشترك."}
                definition_payload = {
                    "name": definition.name,
                    "description": definition.description,
                    "input_schema": _thaw_schema(definition.input_schema),
                    "permission": definition.permission,
                    "requires_approval": definition.requires_approval,
                    "idempotent": definition.idempotent,
                }
                try:
                    reservation = self.idempotency_store.reserve(
                        key=key, tool_name=tool_name, actor_id=actor_id,
                        actor_role=actor_role, arguments=args, definition=definition_payload,
                    )
                except Exception:
                    self._record(actor_role, tool_name, "idempotency_unavailable", {})
                    return {"ok": False, "status": "idempotency_unavailable",
                            "error": "تعذر حجز مفتاح التنفيذ الدائم؛ لم يبدأ التنفيذ."}
                reservation_status = reservation.get("status") if isinstance(reservation, Mapping) else None
                if reservation_status == "replay":
                    replay = reservation.get("result")
                    if not isinstance(replay, dict):
                        return {"ok": False, "status": "idempotency_corrupt",
                                "error": "نتيجة التنفيذ المحفوظة غير صالحة؛ يلزم فحص المشغل."}
                    self._record(actor_role, tool_name, "replayed", {"idempotency": True, "durable": True})
                    return dict(replay)
                if reservation_status != "acquired":
                    self._record(actor_role, tool_name, "idempotency_blocked",
                                 {"reservation_status": str(reservation_status or "invalid")})
                    status = {
                        "running": "idempotency_in_progress",
                        "failed": "idempotency_failed_requires_reconciliation",
                        "conflict": "idempotency_conflict",
                    }.get(reservation_status, "idempotency_unavailable")
                    return {"ok": False, "status": status,
                            "error": "مفتاح التنفيذ محجوز أو متعارض؛ لن نكرر أثراً خارجياً تلقائياً."}
                durable_reserved = True
            elif key in self._idempotency:
                self._record(actor_role, tool_name, "replayed", {"idempotency": True})
                return dict(self._idempotency[key])

        def release_durable_reservation() -> None:
            if durable_reserved and key:
                self.idempotency_store.release(key)

        def fail_durable_reservation(status: str) -> None:
            if durable_reserved and key:
                self.idempotency_store.fail(key, {"ok": False, "status": status})

        if self.mode == "mock":
            result = {
                "ok": True,
                "status": "simulated",
                "tool": tool_name,
                "message": "Mock Mode: لم يتم تنفيذ أي أثر خارجي.",
            }
            self._record(actor_role, tool_name, "simulated", {"argument_keys": list(args)})
            if key:
                self._idempotency[key] = dict(result)
            return result

        # Persist the intent before a live side effect. If durable audit is
        # configured but unavailable, fail closed and do not invoke the handler.
        if not self._record(actor_role, tool_name, "started", {"argument_keys": list(args)}):
            release_durable_reservation()
            return {"ok": False, "status": "audit_unavailable",
                    "error": "تعذر حفظ سجل التدقيق؛ لم يبدأ تنفيذ الأداة."}

        approval_consumed = False
        if definition.requires_approval:
            from approval_store import ApprovalStore
            decision = self.approval_store.consume(
                approval_request_id, tool_name=tool_name, actor_role=actor_role,
                actor_id=actor_id, arguments=args,
                definition=ApprovalStore.definition_payload(definition),
            ) if self.approval_store is not None and approval_request_id and actor_id else {
                "ok": False, "status": "approval_required"
            }
            if not decision.get("ok"):
                release_durable_reservation()
                self._record(actor_role, tool_name, "approval_denied", {"reason": decision.get("status", "denied")})
                return {"ok": False, "status": "approval_" + str(decision.get("status", "denied")),
                        "error": "الموافقة غير صالحة لهذه العملية أو سبق استخدامها."}
            approval_consumed = True

        started = time.monotonic()
        try:
            if getattr(registered.handler, "__geolink_context_aware__", False):
                context = GovernedToolContext._issue(
                    tool_name=tool_name, actor_role=actor_role, actor_id=actor_id,
                    approval_request_id=approval_request_id,
                    approval_consumed=approval_consumed,
                )
                result_value = registered.handler(**args, _geolink_context=context)
            else:
                result_value = registered.handler(**args)
        except Exception as exc:
            fail_durable_reservation("failed")
            self._record(actor_role, tool_name, "failed", {"exception_type": type(exc).__name__})
            return {"ok": False, "status": "failed", "error": "فشل تنفيذ الأداة؛ لا تعاد المحاولة تلقائياً."}

        if isinstance(result_value, Mapping) and result_value.get("ok") is False:
            fail_durable_reservation("handler_rejected")
            self._record(actor_role, tool_name, "handler_rejected", {
                "reason": "handler_reported_failure",
            })
            return {
                "ok": False,
                "status": "handler_rejected",
                "error": "The registered handler reported that the operation was unsuccessful.",
            }

        elapsed = time.monotonic() - started
        if elapsed > self.max_runtime_sec:
            fail_durable_reservation("timeout_exceeded")
            self._record(actor_role, tool_name, "timeout_exceeded", {"elapsed_sec": round(elapsed, 3)})
            return {"ok": False, "status": "timeout_exceeded", "error": "تجاوز التنفيذ حد الزمن بعد عودة المنفذ."}

        try:
            result_bytes = json.dumps(result_value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            fail_durable_reservation("non_json_result")
            self._record(actor_role, tool_name, "failed", {"reason": "non_json_result"})
            return {"ok": False, "status": "failed", "error": "أعاد المنفذ نتيجة غير قابلة للتسلسل."}
        if len(result_bytes) > _MAX_RESULT_BYTES:
            fail_durable_reservation("result_too_large")
            self._record(actor_role, tool_name, "failed", {"reason": "result_too_large"})
            return {"ok": False, "status": "failed", "error": "تجاوزت نتيجة الأداة الحد الأقصى للحجم."}

        result = {"ok": True, "status": "completed", "result": result_value}
        if durable_reserved and key:
            try:
                self.idempotency_store.complete(key, result)
            except Exception:
                self._record(actor_role, tool_name, "idempotency_persist_failed", {})
                return {"ok": False, "status": "idempotency_persist_failed",
                        "error": "اكتمل المنفذ لكن تعذر تثبيت نتيجة التنفيذ؛ المفتاح محجوز لمنع التكرار."}
        elif key:
            self._idempotency[key] = dict(result)
        if not self._record(actor_role, tool_name, "completed", {"elapsed_sec": round(elapsed, 3)}):
            # The handler has already returned successfully; report that fact
            # while explicitly exposing the audit persistence gap.
            result["audit_persisted"] = False
            result["audit_warning"] = "تعذر حفظ حدث اكتمال التنفيذ."
        elif self.audit_store is not None:
            result["audit_persisted"] = True
        return result

    def list_audit_events(self, limit: int = 50) -> List[Dict[str, Any]]:
        safe_limit = max(1, min(int(limit or 50), 500))
        if self.audit_store is not None and callable(getattr(self.audit_store, "list_events", None)):
            return self.audit_store.list_events(safe_limit)
        return list(reversed(self._audit[-safe_limit:]))
