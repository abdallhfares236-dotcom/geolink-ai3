"""Versioned, secret-safe envelopes for GeoLink external task handoffs.

This module validates transport contracts only. It performs no I/O, dispatch,
provider selection, approval, or execution.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
import math
import re
from typing import Any, Mapping

from ai_task_protocol import TaskRequest, validate_task_request

SCHEMA_VERSION = "1.0"
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")
_CODE = re.compile(r"^[a-z][a-z0-9_.-]{0,79}$")
_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./:@+-]{0,499}$")
_SECRET_PARTS = ("apikey", "token", "password", "secret", "credential",
                 "authorization", "privatekey", "clientsecret")


def _timestamp(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError(f"{field_name} must be a timezone-aware ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a timezone-aware ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return value


def _safe_json(value: Any, *, max_bytes: int = 32768) -> Any:
    def inspect(item: Any, depth: int = 0) -> None:
        if depth > 6:
            raise ValueError("structured data nesting exceeds six levels")
        if isinstance(item, dict):
            if len(item) > 100:
                raise ValueError("structured objects are limited to 100 fields")
            for key, child in item.items():
                if not isinstance(key, str) or not key or len(key) > 80:
                    raise ValueError("structured data keys must be short non-empty strings")
                normalized = re.sub(r"[^a-z0-9]", "", key.lower())
                if any(part in normalized for part in _SECRET_PARTS):
                    raise ValueError("secret-like fields are not allowed in external envelopes")
                inspect(child, depth + 1)
        elif isinstance(item, (list, tuple)):
            if len(item) > 100:
                raise ValueError("structured arrays are limited to 100 items")
            for child in item:
                inspect(child, depth + 1)
        elif isinstance(item, str):
            if len(item) > 8000:
                raise ValueError("structured strings are limited to 8000 characters")
        elif item is None or isinstance(item, (bool, int)):
            return
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("structured numbers must be finite")
        else:
            raise ValueError("structured data must be JSON-compatible")
    inspect(value)
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("structured data must be JSON-compatible") from exc
    if len(encoded.encode("utf-8")) > max_bytes:
        raise ValueError(f"structured data exceeds {max_bytes} bytes")
    return json.loads(encoded)


def _usage_data(value: Any) -> dict[str, Any]:
    """Allow only non-secret measured usage fields; never accept arbitrary provider payloads."""
    if not isinstance(value, Mapping):
        raise ValueError("usage must be an object")
    allowed = {"input_tokens", "output_tokens", "total_tokens", "latency_ms"}
    if set(value) - allowed:
        raise ValueError("usage contains unsupported fields")
    result: dict[str, Any] = {}
    for name in ("input_tokens", "output_tokens", "total_tokens"):
        item = value.get(name)
        if item is not None and (not isinstance(item, int) or isinstance(item, bool) or item < 0):
            raise ValueError(f"{name} must be a non-negative integer or None")
        if name in value:
            result[name] = item
    latency = value.get("latency_ms")
    if latency is not None and (
        isinstance(latency, bool) or not isinstance(latency, (int, float))
        or not math.isfinite(float(latency)) or latency < 0
    ):
        raise ValueError("latency_ms must be a finite non-negative number or None")
    if "latency_ms" in value:
        result["latency_ms"] = float(latency) if latency is not None else None
    return result


def _refs(values: Any, field_name: str) -> tuple[str, ...]:
    if not isinstance(values, (tuple, list)) or len(values) > 50:
        raise ValueError(f"{field_name} must be a list of at most 50 references")
    result = tuple(values)
    if any(not isinstance(item, str) or not _REF.fullmatch(item)
           or any(part in {".", ".."} for part in item.split("/")) for item in result):
        raise ValueError(f"{field_name} contains an invalid artifact reference")
    if len(set(result)) != len(result):
        raise ValueError(f"{field_name} must not contain duplicate references")
    return result


@dataclass(frozen=True)
class ExternalTaskEnvelope:
    """Transport metadata plus a validated task; actor identity must be authenticated upstream."""
    correlation_id: str
    idempotency_key: str
    actor_id: str
    created_at: str
    request: TaskRequest | Mapping[str, Any]
    schema_version: str = SCHEMA_VERSION
    input_artifacts: tuple[str, ...] = field(default_factory=tuple)
    provenance: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("correlation_id", "idempotency_key", "actor_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _ID.fullmatch(value):
                raise ValueError(f"{name} must be a valid identifier")
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError("unsupported external task schema_version")
        _timestamp(self.created_at, "created_at")
        request = validate_task_request(self.request)
        if not request.idempotency_key:
            raise ValueError("external task request requires its own idempotency_key")
        object.__setattr__(self, "request", request)
        object.__setattr__(self, "input_artifacts", _refs(self.input_artifacts, "input_artifacts"))
        object.__setattr__(self, "provenance", _safe_json(dict(self.provenance), max_bytes=8192))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "correlation_id": self.correlation_id,
            "idempotency_key": self.idempotency_key,
            "actor_id": self.actor_id,
            "created_at": self.created_at,
            "request": self.request.to_dict(),
            "input_artifacts": list(self.input_artifacts),
            "provenance": _safe_json(dict(self.provenance), max_bytes=8192),
        }


@dataclass(frozen=True)
class ExternalTaskError:
    code: str
    message: str
    retryable: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not _CODE.fullmatch(self.code):
            raise ValueError("error code must be a safe machine-readable identifier")
        if not isinstance(self.message, str) or not self.message.strip() or len(self.message) > 500:
            raise ValueError("error message must be non-empty and at most 500 characters")
        if not isinstance(self.retryable, bool):
            raise ValueError("retryable must be boolean")
        _safe_json({"message": self.message})


@dataclass(frozen=True)
class ExternalTaskResultEnvelope:
    """Structured result of an external handoff; never implies exactly-once effects."""
    correlation_id: str
    task_id: str
    status: str
    completed_at: str
    provider_id: str | None = None
    tool_id: str | None = None
    summary: str = ""
    artifacts: tuple[str, ...] = field(default_factory=tuple)
    usage: Mapping[str, Any] = field(default_factory=dict)
    error: ExternalTaskError | Mapping[str, Any] | None = None
    schema_version: str = SCHEMA_VERSION
    provenance: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("correlation_id", "task_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _ID.fullmatch(value):
                raise ValueError(f"{name} must be a valid identifier")
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError("unsupported external result schema_version")
        if not isinstance(self.status, str) or self.status not in {"completed", "failed", "blocked", "cancelled"}:
            raise ValueError("unsupported external result status")
        _timestamp(self.completed_at, "completed_at")
        for name in ("provider_id", "tool_id"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not _ID.fullmatch(value)):
                raise ValueError(f"{name} must be a valid identifier or None")
        if not isinstance(self.summary, str) or len(self.summary) > 4000:
            raise ValueError("summary must be a string of at most 4000 characters")
        if self.status == "completed" and not self.summary.strip():
            raise ValueError("completed results require a non-empty summary")
        object.__setattr__(self, "artifacts", _refs(self.artifacts, "artifacts"))
        object.__setattr__(self, "usage", _usage_data(self.usage))
        object.__setattr__(self, "provenance", _safe_json(dict(self.provenance), max_bytes=8192))
        error = self.error
        if isinstance(error, Mapping):
            error = ExternalTaskError(**dict(error))
            object.__setattr__(self, "error", error)
        if error is not None and not isinstance(error, ExternalTaskError):
            raise ValueError("error must be an ExternalTaskError or mapping")
        if self.status == "failed" and error is None:
            raise ValueError("failed results require a structured error")
        if self.status != "failed" and error is not None:
            raise ValueError("only failed results may include an error")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "correlation_id": self.correlation_id,
            "task_id": self.task_id,
            "status": self.status,
            "completed_at": self.completed_at,
            "provider_id": self.provider_id,
            "tool_id": self.tool_id,
            "summary": self.summary,
            "artifacts": list(self.artifacts),
            "usage": _usage_data(self.usage),
            "error": asdict(self.error) if self.error is not None else None,
            "provenance": _safe_json(dict(self.provenance), max_bytes=8192),
        }


def validate_external_task(value: ExternalTaskEnvelope | Mapping[str, Any]) -> ExternalTaskEnvelope:
    if isinstance(value, ExternalTaskEnvelope):
        return value
    if not isinstance(value, Mapping):
        raise TypeError("external task envelope must be a mapping")
    return ExternalTaskEnvelope(**dict(value))


def validate_external_result(value: ExternalTaskResultEnvelope | Mapping[str, Any]) -> ExternalTaskResultEnvelope:
    if isinstance(value, ExternalTaskResultEnvelope):
        return value
    if not isinstance(value, Mapping):
        raise TypeError("external result envelope must be a mapping")
    return ExternalTaskResultEnvelope(**dict(value))
